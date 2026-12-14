"""Inline sub-notebook runtime: strict `ip.user_ns` frame stack, `dialoghelper` bridge, and error auto-unfold."""

from __future__ import annotations

import ast
import asyncio
import contextlib
import hashlib
import html
import inspect
import io
import json
import math
import os
import re
import time
import traceback
import typing
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from litlib.config import LitlibConfig, detect_workspace_root, load_config, save_config
from litlib.index import IndexedEntry, NotebookIndex, SearchResults, _subtokenize, read_subnotebook_markdown
from litlib.resolver import (
    call_name_from_path,
    compile_notebook,
    extract_notebook_signature,
    iter_prefix_notebooks,
    load_compiled_entry,
    messages_to_notebook,
    notebook_to_messages,
    read_notebook,
    resolve_notebook_path,
    resolve_relative_prefix,
    write_notebook,
)
from litlib.transform import (
    ParsedInputs,
    ipython_input_transformer,
    parse_inputs_cell,
    parse_inputs_spec,
    parse_return_line,
    transform_source,
)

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
    ) -> None:
        why = f" after {type(exc).__name__}: {exc}" if exc is not None else ""
        super().__init__(f"${call_name} needs an inline unfold{why}; run it from a top-level cell")
        self.call_name, self.nb_path, self.args, self.kwargs, self.exc = call_name, nb_path, args, kwargs, exc
        self.is_edit, self.top, self.arg_names, self.kw_literals, self.tb = is_edit, top, arg_names, kw_literals, tb
        self.arg_types = arg_types
        self.kw_types = dict(kw_types) if kw_types else {}
        self.return_type = return_type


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

    def __init__(self, title: str, detail: str = "", *, tone: str = "indigo", traceback_text: str = "") -> None:
        self.title = title
        self.detail = detail
        self.tone = tone
        self.traceback_text = traceback_text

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
        if module is not None:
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
        function focusTarget() {
            if (!document.hasFocus()) return;
            const el = document.getElementById(id);
            const waitEl = waitId ? document.getElementById(waitId) : el;
            if (!el || !waitEl) {
                if (retries-- > 0) requestAnimationFrame(focusTarget);
                return;
            }
            const vh = window.innerHeight || document.documentElement.clientHeight;
            const r = el.getBoundingClientRect();
            const inView = r.top >= 56 && r.bottom <= vh - 24;
            selectMsg($(el), {centered: !topId && !inView});
            if (wantEdit) enterEditMode();
            else exitEditMode();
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
            "is_ai_scratch": self.is_ai_scratch,
            "ai_prompt": self.ai_prompt,
            "ai_context_hash": self.ai_context_hash,
            "ai_cache_key": self.ai_cache_key,
        }


class LitlibRuntime:
    """Core SolveIt inline runtime bound as `__litlib__` in the IPython kernel."""

    def __init__(
        self,
        *,
        root_dir: Path | str | None = None,
        ip: Any | None = None,
        dialoghelper: Any | None = None,
        config: LitlibConfig | None = None,
    ) -> None:
        self.root_dir = detect_workspace_root(root_dir)
        self.config = config or load_config(self.root_dir)
        self.ip = ip
        self.dh = DialogHelperBridge(dialoghelper)
        self.index = NotebookIndex(self.root_dir, notebooks_dir=self.config.notebooks_dir)
        self._baseline_keys: set[str] = set()
        self._frame_stack: list[ActiveFrame] = []
        self._call_depth: int = 0
        self._pending_post_run: list[Any] = []
        self._post_run_registered: bool = False
        self._pause_exc_registered: bool = False
        self._completer_matcher: Any = None
        self._post_task: Any = None
        # One-shot return memo for auto-replayed caller cells (`(caller_msgid, call_name) -> return_value`)
        # so replaying `%return $!step2()` or `a = $!step1()\nb = $step2(a)` returns the just-emitted value without looping.
        self._replay_return_values: dict[tuple[str, str], Any] = {}
        if self.ip is not None:
            self.snapshot_baseline_ns()

    def register_pause_handler(self) -> None:
        """Install a silent IPython exception handler for `_LitlibPause` (stops multi-`$` cells with zero traceback)."""
        if self.ip is None or self._pause_exc_registered:
            return
        set_exc = getattr(self.ip, "set_custom_exc", None)
        if callable(set_exc):
            set_exc((_LitlibPause,), lambda shell, etype, evalue, tb, tb_offset=None: None)
            self._pause_exc_registered = True

    def complete_dollar(self, text_until_cursor: str) -> tuple[str, list[tuple[str, str]]] | None:
        """Return `(matched_fragment, [(text, kind), ...])` for `$` / `$!` / `$ns.` / `$.` Tab completion, or `None`."""
        m = _COMPLETER_DOLLAR_RE.search(text_until_cursor)
        if not m:
            return None
        typed = m.group(1) or ""
        try:
            self.index.refresh()
        except Exception:
            pass

        prefix_ns: str | None = None
        if typed.startswith("."):
            last_dot = typed.rfind(".")
            frag = typed[last_dot + 1 :]
            raw_prefix = typed[:last_dot] if (last_dot > 0 and typed[last_dot - 1] != ".") else typed[: last_dot + 1]
            try:
                prefix_ns = resolve_relative_prefix(
                    raw_prefix,
                    self.root_dir,
                    notebooks_dir=self.config.notebooks_dir,
                    current_dialog=self._active_dialog_path(),
                )
            except ValueError:
                return frag, []
        elif "." in typed:
            prefix_ns, _, frag = typed.rpartition(".")
        else:
            frag = typed
            prefix_ns = ""

        seen: dict[str, str] = {}
        if prefix_ns:
            dot_prefix = prefix_ns + "."
            if any(seg.startswith("_") for seg in prefix_ns.split(".")):
                candidate_names = [
                    call_name_from_path(p, self.root_dir, self.config.notebooks_dir)
                    for p in iter_prefix_notebooks(self.root_dir, prefix_ns, self.config.notebooks_dir)
                ]
                if prefix_ns == "_litlib":
                    candidate_names.extend(f"_litlib.{k}" for k in self._BUILTIN_LITLIB_SPECS)
            else:
                candidate_names = list(self.index.entries)
            for cname in candidate_names:
                if not cname.startswith(dot_prefix):
                    continue
                rest = cname[len(dot_prefix) :]
                if "." in rest:
                    seg = rest.split(".", 1)[0] + "."
                    seen.setdefault(seg, "module")
                else:
                    seen[rest] = "function"
        else:
            for cname in self.index.entries:
                if "." in cname:
                    seg = cname.split(".", 1)[0] + "."
                    seen.setdefault(seg, "module")
                else:
                    seen[cname] = "function"

        matches = sorted(
            ((seg, kind) for seg, kind in seen.items() if seg.startswith(frag)),
            key=lambda kv: (0 if kv[1] == "function" else 1, kv[0]),
        )
        return frag, matches

    def register_completer(self) -> None:
        """Register an IPython custom Tab-completion matcher for `$` / `$!` / `$ns.` sub-notebook names."""
        completer = getattr(self.ip, "Completer", None)
        if completer is None or not hasattr(completer, "custom_matchers"):
            return
        try:
            from IPython.core.completer import SimpleCompletion, completion_matcher
        except Exception:
            return

        # Remove any stale litlib matcher left over from an earlier reload
        completer.custom_matchers[:] = [
            fn for fn in completer.custom_matchers if getattr(fn, "__name__", "") != "_litlib_dollar_matcher"
        ]

        @completion_matcher(api_version=2)
        def _litlib_dollar_matcher(context: Any) -> dict[str, Any]:
            before = getattr(context, "text_until_cursor", "") or ""
            res = self.complete_dollar(before)
            if res is None:
                return {"completions": [], "suppress": False}
            frag, items = res
            return {
                "completions": [SimpleCompletion(text=seg, type=kind) for seg, kind in items],
                "matched_fragment": frag,
                "suppress": True,
                "ordered": True,
            }

        completer.custom_matchers.append(_litlib_dollar_matcher)
        self._completer_matcher = _litlib_dollar_matcher

        # IPython's `suppress=True` only suppresses competing matchers when completions are non-empty,
        # so wrap `_complete` cleanly to return zero noise when `$ns.` has 0 matching notebooks!
        orig_complete = getattr(completer, "_litlib_orig_complete", None) or getattr(completer, "_complete", None)
        if callable(orig_complete):
            completer._litlib_orig_complete = orig_complete

            def _litlib_wrapped_complete(*, cursor_line: int, cursor_pos: int | None, line_buffer: str | None = None, text: str | None = None, full_text: str | None = None) -> Any:
                buf = line_buffer
                if not buf and full_text:
                    lines = full_text.split("\n")
                    buf = lines[cursor_line] if 0 <= cursor_line < len(lines) else ""
                if buf is None:
                    buf = text or ""
                pos = len(buf) if cursor_pos is None else cursor_pos
                res = self.complete_dollar(buf[:pos])
                if res is not None and not res[1]:
                    completer.matches = []
                    return {}
                return orig_complete(
                    cursor_line=cursor_line,
                    cursor_pos=cursor_pos,
                    line_buffer=line_buffer,
                    text=text,
                    full_text=full_text,
                )

            completer._complete = _litlib_wrapped_complete

    def unregister_completer(self) -> None:
        completer = getattr(self.ip, "Completer", None)
        if completer is None or not hasattr(completer, "custom_matchers"):
            return
        completer.custom_matchers[:] = [
            fn for fn in completer.custom_matchers if getattr(fn, "__name__", "") != "_litlib_dollar_matcher"
        ]
        orig_complete = getattr(completer, "_litlib_orig_complete", None)
        if callable(orig_complete):
            completer._complete = orig_complete
            try:
                delattr(completer, "_litlib_orig_complete")
            except Exception:
                pass
        self._completer_matcher = None

    def snapshot_baseline_ns(self) -> None:
        """Record all pre-existing SolveIt + IPython namespace keys so inline frames preserve them."""
        if self.ip is None:
            return
        self._baseline_keys = set(self.ip.user_ns.keys())
        self._baseline_keys.update({"__litlib__", "litlib_search", "litlib_read", "litlib_extract"})

    def register_post_run_hook(self) -> None:
        if self.ip is None or self._post_run_registered:
            return
        events = getattr(self.ip, "events", None)
        if events is not None and hasattr(events, "register"):
            events.register("post_run_cell", self._on_post_run_cell)
            self._post_run_registered = True

    def _on_post_run_cell(self, _result: Any = None) -> None:
        if not self._pending_post_run:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # no kernel loop (plain scripts, unit tests)
            asyncio.run(self.aflush_post_run())
            return
        # Schedule on the kernel's own loop: never block it waiting on a comm reply only it can deliver
        self._post_task = loop.create_task(self.aflush_post_run(delay=0.05))

    async def aflush_post_run(self, delay: float = 0) -> None:
        """Execute queued post-cell UI mutations (collapse/delete) once `%return` has finished displaying."""
        if delay:
            await asyncio.sleep(delay)
        while self._pending_post_run:
            fn = self._pending_post_run.pop(0)
            try:
                await fn()
            except Exception:
                traceback.print_exc()

    def _current_dialog_path(self) -> str | None:
        return os.environ.get("JUPYGATE_KERNEL_PATH") or None

    def _active_dialog_path(self) -> str | None:
        """Active notebook path for explicit relative `$.` resolution (innermost unfolded frame, else current dialog)."""
        if self._frame_stack:
            return str(self._frame_stack[-1].nb_path)
        return self._current_dialog_path()

    def _checkpoint_file(self) -> Path:
        slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", self._current_dialog_path() or "default")
        return self.root_dir / ".litlib_cache" / f"active_frame_{slug}.json"

    def _save_checkpoint(self) -> None:
        cp = self._checkpoint_file()
        if not self._frame_stack:
            if cp.exists():
                cp.unlink()
            return
        cp.parent.mkdir(parents=True, exist_ok=True)
        cp.write_text(json.dumps([f.to_checkpoint() for f in self._frame_stack], indent=2), encoding="utf-8")

    # ------------------------------------------------------------------
    # Public config, search & read helpers
    # ------------------------------------------------------------------

    def configure(self, *, save: bool = False, **kwargs: Any) -> dict[str, Any]:
        """View or update live settings (`inputs_style`, `notebooks_dir`)."""
        for k, v in kwargs.items():
            if not hasattr(self.config, k):
                raise ValueError(f"Unknown litlib config key: {k!r}")
            setattr(self.config, k, v)
        self.config.validate()
        if "notebooks_dir" in kwargs:
            self.index = NotebookIndex(self.root_dir, notebooks_dir=self.config.notebooks_dir)
        if save:
            save_config(self.config, self.root_dir)
        return self.config.as_dict()

    # Built-in `$_litlib.*` system commands (unified `$` interface for humans and AI)
    _BUILTIN_LITLIB_SPECS: dict[str, tuple[str, str]] = {
        "search": ("(query: str, prefix: str = '', top_k: int = 6)", "Search sub-notebooks under notebooks/ by intent or prefix."),
        "read": ("(name: str)", "Read a sub-notebook as clean Markdown (notes, signature, exported & scratch code)."),
        "extract": ("(name: str, msg_ids: list[str] | str, inputs: str = '', return_expr: str = '', return_type: str = '', assign: str = '', note: str = '')", "Atomically extract dialog cells into a compiled $name(...) sub-notebook."),
        "mv": ("(src: str, dst: str, dry_run: bool = False, force: bool = False)", "Move/rename a sub-notebook or folder, rewriting $ callers and refreshing the index."),
        "archive": ("(patterns: list[str] | str, restore: bool = False, dry_run: bool = False, force: bool = False)", "Archive matching notebooks into notebooks/_archive/ (or restore=True to bring back)."),
        "clean": ("(paths: list[str] | None = None)", "Strip volatile outputs/metadata from notebooks while preserving SolveIt & litlib metadata."),
        "export": ("(namespace: str, out_dir: str, force: bool = False, dry_run: bool = False)", "Export notebooks/<namespace>/ into a standalone zero-litlib Python package."),
        "docs": ("(namespace: str = '*', out_dir: str | None = None, spec_out: str | None = None, check: bool = False, item: str | None = None, build: bool = False)", "Render clean Markdown docs in SolveIt, emit fastship (ship.fast.ai) docs + llms.txt, or sync/check spec (default '*' for all notebooks)."),
        "publish": ("(namespace: str, out_dir: str, with_docs: bool = True, pypi: bool = False, run_tests: bool = False, create_repo: str | None = None, force: bool = False, dry_run: bool = False)", "Export package + build docs + optional pytest gate + CI/PyPI/Pages workflows + GitHub repo."),
    }

    @classmethod
    def _builtin_litlib_entries(cls) -> list[IndexedEntry]:
        entries: list[IndexedEntry] = []
        for cmd, (sig, desc) in cls._BUILTIN_LITLIB_SPECS.items():
            cname = f"_litlib.{cmd}"
            entries.append(
                IndexedEntry(
                    call_name=cname,
                    rel_path=f"builtin/{cmd}",
                    signature=sig,
                    lead=desc,
                    content_hash="builtin",
                    name_tokens=_subtokenize(f"{cname} {sig}"),
                    note_tokens=_subtokenize(desc),
                    code_tokens=[],
                    updated_at=0.0,
                )
            )
        return entries

    def _run_builtin_litlib_sync(self, cmd: str, args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:
        from litlib.docs import build_docs, preview_docs, sync_spec_file
        from litlib.exporter import export_namespace
        from litlib.publisher import publish_namespace
        from litlib.resolver import archive_notebooks, clean_notebook_file, iter_notebooks, restore_notebooks

        if cmd == "search":
            return self.search(*args, **kwargs)
        if cmd == "read":
            return self.read(*args, **kwargs)
        if cmd == "archive":
            pats = args[0] if args else kwargs.pop("patterns")
            rest_args = args[1:]
            pat_list = [pats] if isinstance(pats, str) else list(pats)
            restore = bool(kwargs.pop("restore", rest_args[0] if len(rest_args) > 0 else False))
            dry_run = bool(kwargs.pop("dry_run", rest_args[1] if len(rest_args) > 1 else False))
            force = bool(kwargs.pop("force", rest_args[2] if len(rest_args) > 2 else False))
            fn = restore_notebooks if restore else archive_notebooks
            res = fn(self.root_dir, pat_list, notebooks_dir=self.config.notebooks_dir, dry_run=dry_run, force=force)
            if not dry_run and (res.get("moved") or res.get("restored")):
                self.index.refresh()
            return res
        if cmd == "clean":
            paths = args[0] if args else kwargs.get("paths")
            targets = [Path(p).resolve() for p in paths] if paths else iter_notebooks(self.root_dir, self.config.notebooks_dir)
            cleaned = sum(1 for p in targets if p.is_file() and clean_notebook_file(p))
            return {"cleaned": cleaned, "total": len(targets)}
        if cmd == "export":
            return export_namespace(self.root_dir, *args, notebooks_dir=self.config.notebooks_dir, **kwargs)
        if cmd == "docs":
            ns = args[0] if args else kwargs.pop("namespace", "*")
            out_dir = args[1] if len(args) > 1 else kwargs.pop("out_dir", None)
            spec_out = args[2] if len(args) > 2 else kwargs.pop("spec_out", None)
            check = bool(args[3] if len(args) > 3 else kwargs.pop("check", False))
            item = kwargs.pop("item", None)
            build_site = bool(kwargs.pop("build", False))
            if out_dir is not None:
                return build_docs(
                    self.root_dir,
                    ns,
                    out_dir,
                    notebooks_dir=self.config.notebooks_dir,
                    spec_out=spec_out,
                    check_spec=check,
                    build_site=build_site,
                )
            if spec_out is not None:
                return sync_spec_file(
                    self.root_dir, ns, spec_out, notebooks_dir=self.config.notebooks_dir, check=check
                )
            return preview_docs(self.root_dir, ns, notebooks_dir=self.config.notebooks_dir, item=item)
        if cmd == "publish":
            return publish_namespace(self.root_dir, *args, notebooks_dir=self.config.notebooks_dir, **kwargs)
        if cmd in ("extract", "mv"):
            fn = self.aextract if cmd == "extract" else self.amove
            return _run_now(fn(*args, **kwargs))
        raise KeyError(f"Unknown built-in command: $_litlib.{cmd}")

    async def _arun_builtin_litlib(self, cmd: str, args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:
        if cmd == "search":
            return await self.asearch(*args, **kwargs)
        if cmd == "extract":
            return await self.aextract(*args, **kwargs)
        if cmd == "mv":
            return await self.amove(*args, **kwargs)
        return self._run_builtin_litlib_sync(cmd, args, kwargs)

    def _resolve_search_prefix(self, prefix: str) -> str:
        if prefix and prefix.startswith("."):
            return resolve_relative_prefix(
                prefix,
                self.root_dir,
                notebooks_dir=self.config.notebooks_dir,
                current_dialog=self._active_dialog_path(),
            )
        return prefix

    def search(self, query: str, *, prefix: str = "", top_k: int = 6) -> SearchResults:
        eff_prefix = self._resolve_search_prefix(prefix)
        extra = self._builtin_litlib_entries() if eff_prefix == "_litlib" or eff_prefix.startswith("_litlib.") else None
        return self.index.search(
            query,
            prefix=eff_prefix,
            top_k=top_k,
            link_fn=self.dh.dialog_link if self.dh.available else None,
            extra_entries=extra,
        )

    async def asearch(self, query: str, *, prefix: str = "", top_k: int = 6) -> SearchResults:
        """Top-level `$"query"`: like `search()`, but awaits each hit's `dialog_link` before rendering."""
        eff_prefix = self._resolve_search_prefix(prefix)
        extra = self._builtin_litlib_entries() if eff_prefix == "_litlib" or eff_prefix.startswith("_litlib.") else None
        res = self.index.search(query, prefix=eff_prefix, top_k=top_k, extra_entries=extra)
        if not self.dh.available or not res:
            return res
        links = {h.rel_path: await self.dh.adialog_link(h.rel_path) for h in res}
        return SearchResults(query, res.hits, prefix=res.prefix, link_fn=links.get)

    def read(self, name: str) -> str:
        return read_subnotebook_markdown(
            name,
            self.root_dir,
            notebooks_dir=self.config.notebooks_dir,
            current_dialog=self._active_dialog_path(),
        )

    # ------------------------------------------------------------------
    # Ephemeral AI scratchpad frames: `$?"prompt"` & `$!?"prompt"`
    # ------------------------------------------------------------------

    _AI_SCRATCH_MAX_ENTRIES = 64

    def _ai_scratch_dir(self) -> Path:
        return self.root_dir / ".litlib_cache" / "ai_scratch"

    def _prune_ai_scratch_cache(self) -> None:
        sdir = self._ai_scratch_dir()
        if not sdir.is_dir():
            return
        files = sorted(sdir.glob("*.ipynb"), key=lambda p: p.stat().st_mtime, reverse=True)
        for stale in files[self._AI_SCRATCH_MAX_ENTRIES :]:
            try:
                stale.unlink()
            except OSError:
                pass

    async def _acompute_context_hash(self, caller_msgid: str | None) -> str:
        """Hash the dialog context strictly above `caller_msgid` (by reference — never duplicates context)."""
        h = hashlib.sha256()
        if self.dh.available:
            msgs = await self.dh.find_msgs()
            for m in msgs:
                mid = str(m.get("id") or "")
                if caller_msgid and mid == caller_msgid:
                    break
                if m.get("skipped"):
                    continue
                mtype = str(m.get("msg_type") or "code")
                content = str(m.get("content") or "")
                h.update(f"{mtype}:{content}\n".encode("utf-8", errors="replace"))
                if mtype == "prompt":
                    out = str(m.get("output") or "")
                    h.update(f"out:{out}\n".encode("utf-8", errors="replace"))
        elif self.ip is not None:
            for k in sorted(self.ip.user_ns):
                if k in self._baseline_keys or _is_ipython_internal_key(k):
                    continue
                v = self.ip.user_ns[k]
                h.update(f"{k}:{type(v).__name__}:{repr(v)[:200]}\n".encode("utf-8", errors="replace"))
        return h.hexdigest()[:16]

    @staticmethod
    def _load_cached_ai_result(cache_path: Path) -> tuple[bool, Any]:
        """Return `(hit, value)` from a saved `.litlib_cache/ai_scratch/<key>.ipynb` file."""
        if not cache_path.is_file():
            return False, None
        try:
            nb = read_notebook(cache_path)
            meta = (nb.get("metadata") or {}).get("litlib") or {}
            if meta.get("kind") != "ai_scratch":
                return False, None
            rkind = meta.get("result_kind", "markdown")
            rval = meta.get("result_value")
            ckey = str(meta.get("cache_key") or cache_path.stem)
            if rkind == "json":
                return True, rval
            return True, _LitlibAnswer(str(rval or ""), cached=True, cache_key=ckey)
        except Exception:
            return False, None

    def prompt(self, text: str, *, _force: bool = False, _assign: str | None = None) -> Any:
        """Synchronous entry for `$?"prompt"` (returns cached answer if present; top-level uses `aprompt`)."""
        ctx_hash = hashlib.sha256().hexdigest()[:16]
        if self.ip is not None:
            h = hashlib.sha256()
            for k in sorted(self.ip.user_ns):
                if k in self._baseline_keys or _is_ipython_internal_key(k):
                    continue
                v = self.ip.user_ns[k]
                h.update(f"{k}:{type(v).__name__}:{repr(v)[:200]}\n".encode("utf-8", errors="replace"))
            ctx_hash = h.hexdigest()[:16]
        cache_key = hashlib.sha256(f"{ctx_hash}\n{text}".encode("utf-8")).hexdigest()[:16]
        cache_path = self._ai_scratch_dir() / f"{cache_key}.ipynb"
        if not _force:
            hit, val = self._load_cached_ai_result(cache_path)
            if hit:
                if _assign and self.ip is not None:
                    self.ip.user_ns[_assign] = val
                return val
        raise RuntimeError('$?"..." requires top-level interactive execution in SolveIt (await __litlib__.aprompt).')

    async def aprompt(self, text: str, *, _force: bool = False, _assign: str | None = None) -> Any:
        """Top-level `$?"prompt"` / `$!?"prompt"`: content-addressed AI scratchpad with human-gated `%return`."""
        prompt_text = str(text or "").strip()
        caller_msgid = await self.dh.current_msgid() if self.dh.available else None
        ctx_hash = await self._acompute_context_hash(caller_msgid)
        cache_key = hashlib.sha256(f"{ctx_hash}\n{prompt_text}".encode("utf-8")).hexdigest()[:16]
        cache_path = self._ai_scratch_dir() / f"{cache_key}.ipynb"

        # 1. Content-addressed cache hit (unless `$!?"..."` forces a fresh query)
        if not _force:
            hit, val = self._load_cached_ai_result(cache_path)
            if hit:
                if _assign and self.ip is not None:
                    self.ip.user_ns[_assign] = val
                return val

        # 2. Unfold an ephemeral AI scratchpad frame right below the caller using SolveIt's own native Prompt cell!
        #    - If `$?!"..."` and a cached scratchpad exists, REOPEN its saved history inline WITHOUT auto-running
        #      the prompt cell (symmetric with `$!fn(...)`), so the user can inspect, tweak, re-run, or `%revert`.
        #    - Otherwise create a fresh scratchpad and auto-run the SolveIt Prompt cell.
        #    Shallow-copy parent RAM so the scratchpad can inspect live objects without leaking temp vars back out.
        existing_msgs: list[dict[str, Any]] = []
        if _force and cache_path.is_file():
            try:
                existing_msgs = notebook_to_messages(read_notebook(cache_path))
            except Exception:
                existing_msgs = []
        reopening = bool(existing_msgs)

        fid = uuid.uuid4().hex[:8]
        saved_ns: dict[str, Any] = {}
        if self.ip is not None:
            for k, v in self.ip.user_ns.items():
                if k in self._baseline_keys or _is_ipython_internal_key(k):
                    continue
                saved_ns[k] = v

        short_prompt = prompt_text.splitlines()[0][:72] + ("…" if len(prompt_text) > 72 else "")
        inserted: list[str] = []
        header_msgid: str | None = None
        footer_msgid: str | None = None
        prompt_msgid: str | None = None
        focus_msgid: str | None = None
        if self.dh.available:
            status_lbl = "reopened scratchpad" if reopening else "ephemeral AI scratchpad"
            header_text = (
                f'#### ↳ `$?` "{short_prompt}" *({status_lbl})*\n'
                "Review/iterate & run scratch checks; approve with `%return` (or `%return <expr>`), or `%revert`."
            )
            footer_text = "#### ↰ end `$?`"
            header_msgid = await self.dh.add_msg(
                header_text,
                msg_type="note",
                msgid=caller_msgid,
                position="after",
                meta={"litlib_frame": fid, "litlib_role": "header", "litlib_call": "$?"},
            )
            inserted.append(header_msgid)
            if reopening:
                anchor = header_msgid
                has_ret = False
                for cell_msg in existing_msgs:
                    if cell_msg["msg_type"] == "code" and any(
                        parse_return_line(ln) is not None for ln in str(cell_msg["content"]).splitlines()
                    ):
                        has_ret = True
                    mid = await self.dh.add_msg(
                        cell_msg["content"],
                        msg_type=cell_msg["msg_type"],
                        msgid=anchor,
                        position="after",
                        output=cell_msg["output"],
                        exported=cell_msg["exported"],
                        skipped=cell_msg["skipped"],
                        i_collapsed=cell_msg["i_collapsed"],
                        o_collapsed=cell_msg["o_collapsed"],
                        heading_collapsed=cell_msg["heading_collapsed"],
                        pinned=cell_msg["pinned"],
                        meta={"litlib_frame": fid, "litlib_role": "body"},
                    )
                    inserted.append(mid)
                    if focus_msgid is None:
                        focus_msgid = mid
                    anchor = mid
                if not has_ret:
                    ret_mid = await self.dh.add_msg(
                        "%return",
                        msg_type="code",
                        msgid=anchor,
                        position="after",
                        meta={"litlib_frame": fid, "litlib_role": "return"},
                    )
                    inserted.append(ret_mid)
                    anchor = ret_mid
                footer_msgid = await self.dh.add_msg(
                    footer_text,
                    msg_type="note",
                    msgid=anchor,
                    position="after",
                    skipped=1,
                    meta={"litlib_frame": fid, "litlib_role": "footer", "litlib_call": "$?"},
                )
                inserted.append(footer_msgid)
            else:
                footer_msgid = await self.dh.add_msg(
                    footer_text,
                    msg_type="note",
                    msgid=header_msgid,
                    position="after",
                    skipped=1,
                    meta={"litlib_frame": fid, "litlib_role": "footer", "litlib_call": "$?"},
                )
                ret_msgid = await self.dh.add_msg(
                    "%return",
                    msg_type="code",
                    msgid=header_msgid,
                    position="after",
                    meta={"litlib_frame": fid, "litlib_role": "return"},
                )
                prompt_msgid = await self.dh.add_msg(
                    prompt_text,
                    msg_type="prompt",
                    msgid=header_msgid,
                    position="after",
                    meta={"litlib_frame": fid, "litlib_role": "ai_prompt"},
                )
                inserted.extend([prompt_msgid, ret_msgid, footer_msgid])

        frame = ActiveFrame(
            frame_id=fid,
            call_name=f"?{cache_key[:6]}",
            nb_path=cache_path,
            caller_msgid=caller_msgid,
            header_msgid=header_msgid,
            footer_msgid=footer_msgid,
            assign_target=_assign,
            inserted_msgids=inserted,
            saved_ns=saved_ns,
            is_ai_scratch=True,
            ai_prompt=prompt_text,
            ai_context_hash=ctx_hash,
            ai_cache_key=cache_key,
        )
        self._frame_stack.append(frame)
        self._save_checkpoint()

        if self.dh.available:
            if prompt_msgid:
                p_mid = prompt_msgid

                async def _trigger_ai_prompt() -> None:
                    await self.dh.run_cells(p_mid)

                await self._aschedule_post_run(_trigger_ai_prompt)
            elif focus_msgid:
                f_mid = focus_msgid

                async def _focus_reopened() -> None:
                    await self.dh.focus_cell(f_mid, edit=False, frame_id=fid)

                await self._aschedule_post_run(_focus_reopened)

        if reopening:
            card = _LitlibCard(
                f'↳ Reopened AI scratchpad `$?!` "{short_prompt}"',
                "Loaded saved scratchpad inline (not auto-run). Re-run prompt, iterate, `%return` to save, or `%revert`.",
            )
        else:
            card = _LitlibCard(
                f'↳ AI scratchpad `$?` "{short_prompt}"',
                "Running SolveIt Prompt cell inline (temp vars isolated). Review & run `%return` to approve or `%revert`.",
            )
        if self._pause_exc_registered:
            try:
                from IPython.display import display

                display(card, metadata={"litlib_frame": fid})
            except Exception:
                pass
            raise _LitlibPause() from None
        return card

    # ------------------------------------------------------------------
    # `%inputs` runtime no-op / default binder when executed directly
    # ------------------------------------------------------------------

    def inputs(self, spec: str = "") -> dict[str, Any]:
        """When a `%inputs` cell is re-executed interactively, bind any missing defaults into `user_ns`."""
        parsed = parse_inputs_spec(spec, style="magic")
        if self.ip is None:
            return {}
        ns = self.ip.user_ns
        bound: dict[str, Any] = {}
        for p in parsed.params:
            if p.name in ns:
                bound[p.name] = ns[p.name]
            elif p.default_expr is not None:
                val = eval(p.default_expr, ns, ns)
                ns[p.name] = val
                bound[p.name] = val
        return bound

    # ------------------------------------------------------------------
    # `$foo(...)` & `$!foo(...)` entry point
    # ------------------------------------------------------------------

    def _bind_arguments(
        self,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        *,
        existing_inputs: ParsedInputs | None,
        arg_names: tuple[str, ...],
        kw_literals: tuple[str, ...] = (),
        arg_types: tuple[str, ...] = (),
        kw_types: dict[str, str] | None = None,
        explicit_edit: bool = False,
        call_name: str = "",
    ) -> tuple[dict[str, Any], str, bool]:
        """Bind call arguments into `(inputs_dict, inputs_spec_str, sig_changed)` for inline unfolding."""
        kw_literal_set = set(kw_literals)
        kw_type_map = dict(kw_types or {})
        if existing_inputs is not None and existing_inputs.params:
            # Build a real Python signature so positional/keyword/default binding matches Python exactly
            sig_params: list[inspect.Parameter] = []
            for p in existing_inputs.params:
                default = inspect.Parameter.empty
                if p.default_expr is not None:
                    try:
                        default = eval(p.default_expr, {}, {})
                    except Exception:
                        default = None
                sig_params.append(
                    inspect.Parameter(p.name, inspect.Parameter.POSITIONAL_OR_KEYWORD, default=default)
                )
            sig = inspect.Signature(sig_params)
            try:
                bound = sig.bind(*args, **kwargs)
                bound.apply_defaults()
                if explicit_edit and (kw_literal_set or any(arg_types) or kw_type_map):
                    # On explicit `$!fn(...)`: adopt literal defaults for params without defaults, AND
                    # update parameter type annotations whenever inline `arg: Type` overrides are supplied.
                    upgraded: list[tuple[str, str | None, str | None]] = []
                    changed = False
                    for idx, p in enumerate(existing_inputs.params):
                        ann = p.annotation
                        dflt = p.default_expr
                        call_ann: str | None = None
                        if p.name in kw_type_map:
                            call_ann = kw_type_map[p.name]
                        elif idx < len(args) and idx < len(arg_types) and arg_types[idx]:
                            call_ann = arg_types[idx]
                        if call_ann and self._normalize_type_str(call_ann) != self._normalize_type_str(ann):
                            ann = call_ann
                            changed = True
                        if dflt is None and p.name in kw_literal_set and p.name in kwargs:
                            inferred = self._infer_literal_default(kwargs[p.name])
                            if inferred is not None:
                                dflt = inferred
                                changed = True
                        upgraded.append((p.name, ann, dflt))
                    if changed:
                        new_spec = self._format_valid_signature(upgraded)
                        if new_spec != existing_inputs.raw_spec:
                            return dict(bound.arguments), new_spec, True
                return dict(bound.arguments), existing_inputs.raw_spec, False
            except TypeError:
                # Call signature changed (e.g. `$!step2()` with 0 args when `step2` had `# inputs: a`):
                # rebuild inputs from the new call args while preserving annotations for matching param names.
                existing_by_name = {p.name: p for p in existing_inputs.params}
                out: dict[str, Any] = {}
                pos_ann_by_name: dict[str, str] = {}
                used: set[str] = set()
                for idx, val in enumerate(args):
                    if idx < len(arg_names) and arg_names[idx]:
                        cand = arg_names[idx]
                    elif idx < len(existing_inputs.params):
                        cand = existing_inputs.params[idx].name
                    else:
                        label = f"${call_name}: " if call_name else ""
                        raise ValueError(
                            f"{label}positional argument #{idx + 1} ({val!r}) has no parameter name — "
                            "arguments must be named (pass a variable or keyword argument like `name=value`) "
                            "when creating or adding parameters."
                        ) from None
                    nm = cand
                    suffix = 1
                    while nm in used:
                        nm = f"{cand}_{suffix}"
                        suffix += 1
                    used.add(nm)
                    out[nm] = val
                    if idx < len(arg_types) and arg_types[idx]:
                        pos_ann_by_name[nm] = arg_types[idx]
                out.update(kwargs)
                # Build `(name, annotation, default_expr)` preserving annotations & trailing defaults safely
                param_items: list[tuple[str, str | None, str | None]] = []
                for k in out.keys():
                    override_ann = kw_type_map.get(k) or pos_ann_by_name.get(k)
                    if k in existing_by_name:
                        ep = existing_by_name[k]
                        param_items.append((k, override_ann or ep.annotation, ep.default_expr))
                    elif k in kwargs:
                        dflt = self._infer_literal_default(kwargs[k]) if k in kw_literal_set else None
                        param_items.append((k, override_ann, dflt))
                    else:
                        param_items.append((k, override_ann, None))
                return out, self._format_valid_signature(param_items), True

        bound_map: dict[str, Any] = {}
        used_new: set[str] = set()
        pos_items: list[tuple[str, str | None, str | None]] = []
        for idx, val in enumerate(args):
            if idx < len(arg_names) and arg_names[idx]:
                cand = arg_names[idx]
            else:
                label = f"${call_name}: " if call_name else ""
                raise ValueError(
                    f"{label}positional argument #{idx + 1} ({val!r}) has no parameter name — "
                    "arguments must be named (pass a variable or keyword argument like `name=value`) "
                    "when creating or adding parameters."
                )
            nm = cand
            suffix = 1
            while nm in used_new:
                nm = f"{cand}_{suffix}"
                suffix += 1
            used_new.add(nm)
            bound_map[nm] = val
            ann = arg_types[idx] if idx < len(arg_types) and arg_types[idx] else None
            pos_items.append((nm, ann, None))
        kw_items: list[tuple[str, str | None, str | None]] = []
        for k, v in kwargs.items():
            bound_map[k] = v
            dflt = self._infer_literal_default(v) if k in kw_literal_set else None
            kw_items.append((k, kw_type_map.get(k), dflt))
        # If an existing notebook had 0 inputs (`# inputs:`) and is now called with args, mark sig_changed!
        sig_changed = bool(bound_map) and (existing_inputs is not None)
        spec_str = self._format_valid_signature(pos_items + kw_items)
        return bound_map, spec_str, sig_changed

    @staticmethod
    def _infer_literal_default(val: Any) -> str | None:
        """Infer a clean Python literal default for scalar keyword arguments (e.g. `factor=2`, `sep=','`)."""
        if val is None or isinstance(val, (bool, int)):
            return repr(val)
        if isinstance(val, float) and math.isfinite(val):
            return repr(val)
        if isinstance(val, str) and len(val) <= 40 and "\n" not in val and "\r" not in val:
            return repr(val)
        return None

    @staticmethod
    def _format_valid_signature(items: list[tuple[str, str | None, str | None]]) -> str:
        """Format `(name, annotation, default_expr)` list, dropping non-trailing defaults so Python syntax stays valid."""
        seen_required = False
        cleaned_rev: list[tuple[str, str | None, str | None]] = []
        for nm, ann, dflt in reversed(items):
            if dflt is None:
                seen_required = True
                cleaned_rev.append((nm, ann, None))
            elif seen_required:
                cleaned_rev.append((nm, ann, None))
            else:
                cleaned_rev.append((nm, ann, dflt))
        parts: list[str] = []
        for nm, ann, dflt in reversed(cleaned_rev):
            s = f"{nm}: {ann}" if ann else nm
            if dflt is not None:
                s = f"{s} = {dflt}" if ann else f"{s}={dflt}"
            parts.append(s)
        return ", ".join(parts)

    @staticmethod
    def _matches_annotation(val: Any, ann: Any) -> bool:
        """Best-effort runtime check for concrete/generic/union annotations (never falsely rejects unknown types)."""
        if ann is inspect.Parameter.empty or ann is Any or ann is object:
            return True
        if ann is None:
            return val is None
        origin = typing.get_origin(ann)
        if origin is typing.Union or str(type(ann)) == "<class 'types.UnionType'>":
            return any(LitlibRuntime._matches_annotation(val, a) for a in typing.get_args(ann))
        if origin is tuple:
            if not isinstance(val, tuple):
                return False
            t_args = typing.get_args(ann)
            if not t_args:
                return True
            if len(t_args) == 1 and t_args[0] == ():
                return len(val) == 0
            if len(t_args) == 2 and t_args[1] is Ellipsis:
                return True
            return len(val) == len(t_args) and all(
                LitlibRuntime._matches_annotation(v, a) for v, a in zip(val, t_args, strict=True)
            )
        if origin is not None:
            return isinstance(val, origin) if isinstance(origin, type) else True
        if ann is float:
            return isinstance(val, (int, float)) and not isinstance(val, bool)
        if ann is int:
            return isinstance(val, int) and not isinstance(val, bool)
        if isinstance(ann, type):
            return isinstance(val, ann)
        return True

    @staticmethod
    def _is_valid_type_annotation(ann: Any) -> bool:
        """Return True if `ann` is a real Python type / typing construct (rejecting typos or non-type values like `123`)."""
        if ann is None or ann is Any or isinstance(ann, type):
            return True
        if typing.get_origin(ann) is not None or str(type(ann)) == "<class 'types.UnionType'>":
            return True
        return hasattr(ann, "__origin__") or isinstance(ann, typing.TypeVar)

    @classmethod
    def _validate_return_type(
        cls,
        call_name: str,
        value: Any,
        return_type: str | None,
        namespace: dict[str, Any] | None = None,
        *,
        strict: bool = False,
    ) -> None:
        """Validate a returned value against a `-> T` annotation.

        When `strict=True` (inside `%return`), unknown/invalid annotations like `-> flo` raise `TypeError`
        and keep the frame open; when `strict=False` (compiled call), unresolved local imports fail open.
        """
        if not return_type or not return_type.strip():
            return
        eval_ns: dict[str, Any] = {"Any": Any}
        if namespace:
            eval_ns.update(namespace)
        try:
            resolved = eval(return_type, eval_ns)
        except Exception as exc:
            if strict:
                raise TypeError(
                    f"${call_name}: invalid return type '{return_type}' ({type(exc).__name__}: {exc})"
                ) from None
            return
        if strict and not cls._is_valid_type_annotation(resolved):
            raise TypeError(
                f"${call_name}: '{return_type}' is not a valid type annotation (got {type(resolved).__name__})"
            )
        if not cls._matches_annotation(value, resolved):
            raise TypeError(
                f"${call_name}: return value expected {return_type}, "
                f"got {type(value).__name__} ({value!r})"
            )

    @classmethod
    def _validate_input_annotations(
        cls,
        call_name: str,
        parsed_inputs: ParsedInputs,
        inputs_bound: dict[str, Any],
        namespace: dict[str, Any] | None = None,
    ) -> None:
        """Strictly validate `# inputs:` annotations on `%return` (catches typos like `flo` AND live input mismatches)."""
        if not parsed_inputs.params:
            return
        eval_ns: dict[str, Any] = {"Any": Any}
        if namespace:
            eval_ns.update(namespace)
        for p in parsed_inputs.params:
            if not p.annotation or not p.annotation.strip():
                continue
            ann_str = p.annotation.strip()
            try:
                resolved = eval(ann_str, eval_ns)
            except Exception as exc:
                raise TypeError(
                    f"${call_name}: invalid input type '{ann_str}' for '{p.name}' ({type(exc).__name__}: {exc})"
                ) from None
            if not cls._is_valid_type_annotation(resolved):
                raise TypeError(
                    f"${call_name}: '{ann_str}' for '{p.name}' is not a valid type annotation (got {type(resolved).__name__})"
                )
            if p.name in inputs_bound:
                val = inputs_bound[p.name]
                if not cls._matches_annotation(val, resolved):
                    raise TypeError(
                        f"${call_name}: input '{p.name}' is {type(val).__name__} ({val!r}), "
                        f"which doesn't match annotation '{ann_str}' — update `# inputs:` to change or widen its type."
                    )

    @classmethod
    def _detect_input_mismatches(
        cls,
        parsed_inputs: ParsedInputs,
        inputs_bound: dict[str, Any],
        namespace: dict[str, Any] | None = None,
    ) -> list[str]:
        """Non-raising helper to surface input-type mismatches in the `$!` unfold header."""
        eval_ns: dict[str, Any] = {"Any": Any}
        if namespace:
            eval_ns.update(namespace)
        mismatches: list[str] = []
        for p in parsed_inputs.params:
            if not p.annotation or p.name not in inputs_bound:
                continue
            try:
                resolved = eval(p.annotation.strip(), eval_ns)
            except Exception:
                continue
            val = inputs_bound[p.name]
            if not cls._matches_annotation(val, resolved):
                mismatches.append(f"`{p.name}` (got `{type(val).__name__}`, annotated `{p.annotation.strip()}`)")
        return mismatches

    @staticmethod
    def _normalize_type_str(ann: str | None) -> str:
        """Canonicalize a type annotation string (e.g. `float|str` == `float | str`) for comparison."""
        if not ann or not ann.strip():
            return ""
        s = ann.strip()
        try:
            return ast.unparse(ast.parse(s, mode="eval"))
        except SyntaxError:
            return s

    @classmethod
    def _validate_call_site_annotations(
        cls,
        call_name: str,
        compiled_inputs: ParsedInputs,
        compiled_return_type: str | None,
        args: tuple[Any, ...],
        arg_types: tuple[str, ...],
        kw_types: dict[str, str],
        call_return_type: str | None = None,
    ) -> None:
        """On normal `$fn(x: T) -> R` calls, assert call-site annotations match the existing function's signature."""
        if not (any(arg_types) or kw_types or call_return_type):
            return
        by_name = {p.name: p for p in compiled_inputs.params}
        sig_str = compiled_inputs.signature_str()
        checks: list[tuple[str, str]] = []
        for idx, ann in enumerate(arg_types):
            if ann and idx < len(args) and idx < len(compiled_inputs.params):
                checks.append((compiled_inputs.params[idx].name, ann))
        for k, ann in kw_types.items():
            if ann and k in by_name:
                checks.append((k, ann))
        for pname, call_ann in checks:
            existing_ann = by_name[pname].annotation
            if cls._normalize_type_str(call_ann) != cls._normalize_type_str(existing_ann):
                existing_disp = f"'{pname}: {existing_ann}'" if existing_ann else f"untyped '{pname}'"
                raise TypeError(
                    f"${call_name}{sig_str}: call-site annotation '{pname}: {call_ann}' does not match existing {existing_disp}\n"
                    f"Tip: run `$!{call_name}(...)` to update its input types inline."
                )
        if call_return_type and cls._normalize_type_str(call_return_type) != cls._normalize_type_str(compiled_return_type):
            existing_disp = f"'-> {compiled_return_type}'" if compiled_return_type else "untyped return"
            raise TypeError(
                f"${call_name}{sig_str}: call-site return annotation '-> {call_return_type}' "
                f"does not match existing {existing_disp}\n"
                f"Tip: run `$!{call_name}(...) -> {call_return_type}` to update its return type inline."
            )

    @classmethod
    def _validate_type_expr(
        cls,
        call_name: str,
        ann_str: str,
        label: str,
        namespace: dict[str, Any] | None = None,
    ) -> None:
        """Strictly validate that `ann_str` resolves to a real Python type annotation (catches typos like `flo`)."""
        eval_ns: dict[str, Any] = {"Any": Any}
        if namespace:
            eval_ns.update(namespace)
        try:
            resolved = eval(ann_str.strip(), eval_ns)
        except Exception as exc:
            raise TypeError(
                f"${call_name}: invalid {label} type '{ann_str.strip()}' ({type(exc).__name__}: {exc})"
            ) from None
        if not cls._is_valid_type_annotation(resolved):
            raise TypeError(
                f"${call_name}: '{ann_str.strip()}' is not a valid {label} type annotation (got {type(resolved).__name__})"
            )

    @staticmethod
    def _rewrite_return_cell_type(content: str, new_return_type: str) -> str:
        """Update the trailing `-> ReturnType` on the last `%return` line inside a code cell."""
        lines = content.splitlines()
        for idx in range(len(lines) - 1, -1, -1):
            pr = parse_return_line(lines[idx])
            if pr is not None:
                flag = f" --{pr.on_return}" if pr.on_return else ""
                lines[idx] = f"%return{flag} {pr.expr} -> {new_return_type}"
                return "\n".join(lines)
        return content

    @classmethod
    def _validate_call_args(
        cls,
        call_name: str,
        entry_fn: Any,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
    ) -> None:
        """Validate argument count/names and resolvable type annotations BEFORE running the notebook body.

        Raises a clean `TypeError` (with `$!` edit hint) instead of unfolding on call-site mistakes.
        """
        raw_sig = inspect.signature(entry_fn)
        user_params = [p for nm, p in raw_sig.parameters.items() if nm != "__litlib__"]
        user_sig = raw_sig.replace(parameters=user_params)
        try:
            bound = user_sig.bind(*args, **kwargs)
        except TypeError as exc:
            raise TypeError(
                f"${call_name}{user_sig}: {exc}\n"
                f"Tip: run `$!{call_name}(...)` to edit its inputs/signature inline."
            ) from None

        bound.apply_defaults()
        try:
            hints = typing.get_type_hints(entry_fn)
        except Exception:
            hints = {}
        for pname, pval in bound.arguments.items():
            ann = hints.get(pname, inspect.Parameter.empty)
            if ann is inspect.Parameter.empty:
                continue
            if not cls._matches_annotation(pval, ann):
                ann_str = getattr(ann, "__name__", str(ann))
                raise TypeError(
                    f"${call_name}{user_sig}: argument '{pname}' expected {ann_str}, "
                    f"got {type(pval).__name__} ({pval!r})\n"
                    f"Tip: run `$!{call_name}(...)` to edit its inputs/types inline."
                )

    def call(
        self,
        name: str,
        *args: Any,
        _edit: bool = False,
        _assign: str | None = None,
        _arg_names: tuple[str, ...] = (),
        _kw_literals: tuple[str, ...] = (),
        _arg_types: tuple[str, ...] = (),
        _kw_types: dict[str, str] | None = None,
        _return_type: str | None = None,
        **kwargs: Any,
    ) -> Any:
        """Execute `$name(...)` via its compiled module; raise `_LitlibPendingUnfold` when it must unfold inline.

        Never touches `dialoghelper` (compiled modules call this synchronously); top-level `acall()` performs the unfold.
        """
        nb_path, call_name = resolve_notebook_path(
            name,
            self.root_dir,
            notebooks_dir=self.config.notebooks_dir,
            current_dialog=self._active_dialog_path(),
        )

        # 0. Built-in `$_litlib.<cmd>(...)` system command (unless overridden by an actual notebook on disk or `$!`)
        if not _edit and not nb_path.is_file() and call_name.startswith("_litlib."):
            cmd = call_name[len("_litlib.") :]
            if cmd in self._BUILTIN_LITLIB_SPECS:
                return self._run_builtin_litlib_sync(cmd, args, kwargs)

        # 1. Explicit edit (`$!name(...)`) or missing notebook -> inline unfold
        if _edit or not nb_path.is_file():
            raise _LitlibPendingUnfold(
                call_name,
                nb_path,
                args,
                kwargs,
                is_edit=nb_path.is_file(),
                top=self._call_depth == 0,
                arg_names=_arg_names,
                kw_literals=_kw_literals,
                arg_types=_arg_types,
                kw_types=_kw_types,
                return_type=_return_type,
            )

        # 2. Existing notebook -> compile, validate call-boundary args/types cleanly (no auto-unfold on bad call args!),
        #    then execute body (unfolding inline only if an error happens INSIDE the notebook body).
        try:
            compiled = compile_notebook(nb_path, self.root_dir, notebooks_dir=self.config.notebooks_dir)
            entry_fn = load_compiled_entry(compiled, runtime=self)
        except Exception as exc:
            raise _LitlibPendingUnfold(
                call_name,
                nb_path,
                args,
                kwargs,
                exc,
                is_edit=True,
                top=self._call_depth == 0,
                arg_names=_arg_names,
                kw_literals=_kw_literals,
                arg_types=_arg_types,
                kw_types=_kw_types,
                return_type=_return_type,
                tb=traceback.format_exc(),
            ) from exc

        self._validate_call_args(call_name, entry_fn, args, kwargs)
        self._validate_call_site_annotations(
            call_name, compiled.inputs, compiled.return_type, args, _arg_types, _kw_types or {}, _return_type
        )

        self._call_depth += 1
        try:
            res = entry_fn(*args, __litlib__=self, **kwargs)
            if compiled.return_type:
                self._validate_return_type(call_name, res, compiled.return_type, getattr(entry_fn, "__globals__", None))
            return res
        except _LitlibPendingUnfold:
            raise  # the innermost failing `$call` unfolds, once
        except Exception as exc:
            raise _LitlibPendingUnfold(
                call_name,
                nb_path,
                args,
                kwargs,
                exc,
                is_edit=True,
                top=self._call_depth == 1,
                arg_names=_arg_names,
                kw_literals=_kw_literals,
                arg_types=_arg_types,
                kw_types=_kw_types,
                return_type=_return_type,
                tb=traceback.format_exc(),
            ) from exc
        finally:
            self._call_depth -= 1

    async def acall(
        self,
        name: str,
        *args: Any,
        _edit: bool = False,
        _assign: str | None = None,
        _arg_names: tuple[str, ...] = (),
        _kw_literals: tuple[str, ...] = (),
        _arg_types: tuple[str, ...] = (),
        _kw_types: dict[str, str] | None = None,
        _return_type: str | None = None,
        **kwargs: Any,
    ) -> Any:
        """Top-level `$name(...)`: run `call()`, unfolding inline on the kernel's own loop when it must."""
        # Handle async built-in `$_litlib.<cmd>(...)` directly on the running event loop
        if not _edit:
            nb_path_chk, cname_chk = resolve_notebook_path(
                name,
                self.root_dir,
                notebooks_dir=self.config.notebooks_dir,
                current_dialog=self._active_dialog_path(),
            )
            if not nb_path_chk.is_file() and cname_chk.startswith("_litlib."):
                cmd = cname_chk[len("_litlib.") :]
                if cmd in self._BUILTIN_LITLIB_SPECS:
                    res = await self._arun_builtin_litlib(cmd, args, kwargs)
                    if _assign and self.ip is not None:
                        self.ip.user_ns[_assign] = res
                    return res

        if self._replay_return_values and self.dh.available:
            _, resolved_name = resolve_notebook_path(
                name,
                self.root_dir,
                notebooks_dir=self.config.notebooks_dir,
                current_dialog=self._active_dialog_path(),
            )
            curr_mid = await self.dh.current_msgid()
            if curr_mid and (curr_mid, resolved_name) in self._replay_return_values:
                # During `run_cell_async` replay, keep memoized values across multi-`$!` steps until the whole cell finishes!
                if self.dh._msgid_override:
                    return self._replay_return_values[(curr_mid, resolved_name)]
                return self._replay_return_values.pop((curr_mid, resolved_name))
        try:
            return self.call(
                name,
                *args,
                _edit=_edit,
                _assign=_assign,
                _arg_names=_arg_names,
                _kw_literals=_kw_literals,
                _arg_types=_arg_types,
                _kw_types=_kw_types,
                _return_type=_return_type,
                **kwargs,
            )
        except _LitlibPendingUnfold as p:
            err = f"{type(p.exc).__name__}: {p.exc}" if p.exc is not None else None
            card = await self._aenter_inline_frame(
                call_name=p.call_name,
                nb_path=p.nb_path,
                args=p.args,
                kwargs=p.kwargs,
                assign_target=_assign if p.top else None,
                arg_names=p.arg_names,
                kw_literals=p.kw_literals,
                arg_types=p.arg_types,
                kw_types=p.kw_types,
                call_return_type=p.return_type,
                is_edit=p.is_edit,
                error_summary=err,
                force_replay=not p.top,
                explicit_edit=_edit,
                raw_call_name=name,
            )
            if not p.top:
                card = _LitlibCard(
                    f"↳ Unfolded ${p.call_name} for debugging",
                    err or "missing sub-notebook",
                    tone="rose",
                    traceback_text=p.tb,
                )
            elif p.tb:
                card.traceback_text = p.tb
            if self._pause_exc_registered:
                try:
                    from IPython.display import display

                    display(card, metadata={"litlib_frame": self._frame_stack[-1].frame_id})
                except Exception:
                    pass
                raise _LitlibPause() from None
            return card

    # ------------------------------------------------------------------
    # Strict Scope Push + Inline Unfold
    # ------------------------------------------------------------------

    def _push_strict_ns(self, inputs_bound: dict[str, Any]) -> dict[str, Any]:
        """Mutate `ip.user_ns` in-place to strictly isolate child frame while keeping SolveIt baselines."""
        if self.ip is None:
            return {}
        ns = self.ip.user_ns
        saved: dict[str, Any] = {}
        for k in list(ns.keys()):
            if k in self._baseline_keys or _is_ipython_internal_key(k):
                continue
            saved[k] = ns.pop(k)
        ns.update(inputs_bound)
        return saved

    def _pop_strict_ns(self, frame: ActiveFrame, *, return_value: Any = None, bind_return: bool = False) -> None:
        if self.ip is None:
            return
        ns = self.ip.user_ns
        for k in list(ns.keys()):
            if k in self._baseline_keys or _is_ipython_internal_key(k):
                continue
            ns.pop(k, None)
        ns.update(frame.saved_ns)
        if bind_return and frame.assign_target:
            ns[frame.assign_target] = return_value

    def _format_inputs_cell(self, spec: str) -> str:
        if self.config.inputs_style == "magic":
            return f"%inputs {spec}".strip()
        return f"# inputs: {spec}".rstrip()

    async def _aenter_inline_frame(
        self,
        *,
        call_name: str,
        nb_path: Path,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        assign_target: str | None,
        arg_names: tuple[str, ...],
        kw_literals: tuple[str, ...] = (),
        arg_types: tuple[str, ...] = (),
        kw_types: dict[str, str] | None = None,
        call_return_type: str | None = None,
        is_edit: bool,
        error_summary: str | None = None,
        force_replay: bool = False,
        explicit_edit: bool = False,
        raw_call_name: str = "",
    ) -> _LitlibCard:
        existing_nb = read_notebook(nb_path) if is_edit and nb_path.is_file() else None
        existing_inputs, existing_ret_type = (
            extract_notebook_signature(existing_nb) if existing_nb is not None else (None, None)
        )
        inputs_bound, inputs_spec, sig_changed = self._bind_arguments(
            args,
            kwargs,
            existing_inputs=existing_inputs,
            arg_names=arg_names,
            kw_literals=kw_literals,
            arg_types=arg_types,
            kw_types=kw_types,
            explicit_edit=explicit_edit,
            call_name=call_name,
        )
        # If inline call-site type annotations (`$fn(xs: list[float]) -> list[float]`) were supplied,
        # validate those supplied annotations immediately BEFORE unfolding so typos (`flo`) or value mismatches fail fast!
        caller_ns = self.ip.user_ns if self.ip is not None else None
        if any(arg_types) or kw_types:
            parsed_all = parse_inputs_spec(inputs_spec, style="meta")
            supplied_names = set((kw_types or {}).keys())
            for idx, ann in enumerate(arg_types):
                if ann and idx < len(parsed_all.params):
                    supplied_names.add(parsed_all.params[idx].name)
            supplied_only = ParsedInputs(
                params=tuple(p for p in parsed_all.params if p.name in supplied_names),
                raw_spec=inputs_spec,
                style="meta",
            )
            self._validate_input_annotations(call_name, supplied_only, inputs_bound, caller_ns)
        if call_return_type:
            self._validate_type_expr(call_name, call_return_type, "return", caller_ns)

        caller_msgid = await self.dh.current_msgid()
        caller_source: str | None = None
        if self.dh.available and caller_msgid:
            cmsg = await self.dh.read_msg_by_id(caller_msgid)
            if isinstance(cmsg, dict):
                caller_source = str(cmsg.get("content") or "")
        # `_needs_caller_replay` already returns False for standalone `$!foo()` / `res = $!foo()`,
        # while returning True for `%return $!step2()` or `a = $!step1()\nb = $step2(a)`!
        direct_parent_return = bool(self._frame_stack) and not force_replay and _is_direct_return_call(caller_source)
        replay_caller = (not direct_parent_return) and (force_replay or _needs_caller_replay(caller_source))
        # When caller will be replayed cleanly after `%return`, don't double-bind `_assign` prematurely
        eff_assign = None if (replay_caller or direct_parent_return) else assign_target

        fid = uuid.uuid4().hex[:8]
        saved_ns = self._push_strict_ns(inputs_bound)

        inserted: list[str] = []
        header_msgid: str | None = None
        footer_msgid: str | None = None
        focus_msgid: str | None = None
        had_inputs_cell = False
        footer_text = f"#### ↰ end `${call_name}`"
        if self.dh.available:
            status_tag = f"error: {error_summary}" if error_summary else ("editing" if is_edit else "new")
            eff_ret_disp = call_return_type or existing_ret_type
            sig_disp = f"({inputs_spec})" if inputs_spec else "()"
            if eff_ret_disp:
                sig_disp = f"{sig_disp} -> {eff_ret_disp}"
            eff_parsed_in = parse_inputs_spec(inputs_spec, style="meta")
            input_mismatches = self._detect_input_mismatches(
                eff_parsed_in, inputs_bound, self.ip.user_ns if self.ip is not None else None
            )
            mismatch_line = (
                f"\n⚠ Type mismatch on {', '.join(input_mismatches)} — update `# inputs:` before `%return`."
                if input_mismatches
                else ""
            )
            header_text = (
                f"#### ↳ `${call_name}{sig_disp}` ({status_tag})\n"
                f"Finish with `%return <expr>` or undo with `%revert`.{mismatch_line}"
            )
            anchor = caller_msgid
            header_msgid = await self.dh.add_msg(
                header_text,
                msg_type="note",
                msgid=anchor,
                position="after",
                meta={"litlib_frame": fid, "litlib_role": "header", "litlib_call": call_name},
            )
            inserted.append(header_msgid)
            anchor = header_msgid

            if existing_nb is not None:
                # Dump the exact literate cells & outputs from `notebooks/<call_name>.ipynb`.
                # If the call signature changed (e.g. `$!step2()` with 0 args when `step2` had `# inputs: a`),
                # update the unfolded inputs cell automatically to match the new call arguments.
                existing_msgs = notebook_to_messages(existing_nb)
                has_explicit_inputs_cell = any(
                    m["msg_type"] == "code" and parse_inputs_cell(m["content"]) is not None for m in existing_msgs
                )
                has_typed_metadata = (not has_explicit_inputs_cell) and any(
                    bool(p.annotation) for p in eff_parsed_in.params
                )
                if has_typed_metadata:
                    # Surface metadata-only input annotations so `$!` makes editing/widening types a 1-line change.
                    surf_mid = await self.dh.add_msg(
                        f"# inputs: {inputs_spec}".rstrip(),
                        msg_type="code",
                        msgid=anchor,
                        position="after",
                        meta={"litlib_frame": fid, "litlib_role": "inputs"},
                    )
                    inserted.append(surf_mid)
                    anchor = surf_mid
                    had_inputs_cell = True
                elif has_explicit_inputs_cell:
                    had_inputs_cell = True

                first_code_mid: str | None = None
                first_body_mid: str | None = None
                updated_inputs = False
                # Find the last code cell containing `%return` so `$!fn(...) -> NewType` updates its `-> T` cleanly
                last_ret_idx = -1
                if explicit_edit and call_return_type:
                    for i_m in range(len(existing_msgs) - 1, -1, -1):
                        if existing_msgs[i_m]["msg_type"] == "code" and any(
                            parse_return_line(ln) is not None
                            for ln in str(existing_msgs[i_m]["content"]).splitlines()
                        ):
                            last_ret_idx = i_m
                            break
                for m_idx, cell_msg in enumerate(existing_msgs):
                    cell_content = cell_msg["content"]
                    is_in_cell = cell_msg["msg_type"] == "code" and parse_inputs_cell(cell_content) is not None
                    if is_in_cell and sig_changed and not updated_inputs:
                        cell_lines = cell_content.splitlines()
                        first_ln = cell_lines[0].strip() if cell_lines else ""
                        if first_ln.startswith("%%inputs"):
                            cell_content = f"%%inputs\n{inputs_spec}".rstrip()
                        else:
                            new_first = f"%inputs {inputs_spec}".strip() if first_ln.startswith("%inputs") else f"# inputs: {inputs_spec}".rstrip()
                            cell_content = "\n".join([new_first, *cell_lines[1:]]) if len(cell_lines) > 1 else new_first
                        updated_inputs = True
                    if m_idx == last_ret_idx and call_return_type:
                        cell_content = self._rewrite_return_cell_type(cell_content, call_return_type)
                    mid = await self.dh.add_msg(
                        cell_content,
                        msg_type=cell_msg["msg_type"],
                        msgid=anchor,
                        position="after",
                        output=cell_msg["output"],
                        exported=cell_msg["exported"],
                        skipped=cell_msg["skipped"],
                        i_collapsed=cell_msg["i_collapsed"],
                        o_collapsed=cell_msg["o_collapsed"],
                        heading_collapsed=cell_msg["heading_collapsed"],
                        pinned=cell_msg["pinned"],
                        meta={"litlib_frame": fid, "litlib_role": "inputs" if is_in_cell else "body"},
                    )
                    inserted.append(mid)
                    if cell_msg["msg_type"] == "code":
                        if first_code_mid is None:
                            first_code_mid = mid
                        if first_body_mid is None and not is_in_cell:
                            first_body_mid = mid
                    anchor = mid
                footer_msgid = await self.dh.add_msg(
                    footer_text,
                    msg_type="note",
                    msgid=anchor,
                    position="after",
                    skipped=1,
                    meta={"litlib_frame": fid, "litlib_role": "footer", "litlib_call": call_name},
                )
                inserted.append(footer_msgid)
                focus_msgid = first_body_mid or first_code_mid or header_msgid
            else:
                # Fresh minimal scaffold:
                # - `inputs_style="meta"` (default): 4 cells [header, body, %return, footer] (inputs stored in metadata)
                # - `inputs_style="comment"|"magic"`: 5 cells [header, inputs, body, %return, footer]
                # Always insert blank `body` LAST so SolveIt's own last-added selection lands naturally on `body`!
                after_anchor = header_msgid
                if self.config.inputs_style in ("comment", "magic"):
                    inputs_mid = await self.dh.add_msg(
                        self._format_inputs_cell(inputs_spec),
                        msg_type="code",
                        msgid=header_msgid,
                        position="after",
                        meta={"litlib_frame": fid, "litlib_role": "inputs"},
                    )
                    inserted.append(inputs_mid)
                    after_anchor = inputs_mid
                    had_inputs_cell = True
                footer_msgid = await self.dh.add_msg(
                    footer_text,
                    msg_type="note",
                    msgid=after_anchor,
                    position="after",
                    skipped=1,
                    meta={"litlib_frame": fid, "litlib_role": "footer", "litlib_call": call_name},
                )
                ret_mid = await self.dh.add_msg(
                    "%return ",
                    msg_type="code",
                    msgid=after_anchor,
                    position="after",
                    meta={"litlib_frame": fid, "litlib_role": "return"},
                )
                body_mid = await self.dh.add_msg(
                    "",
                    msg_type="code",
                    msgid=after_anchor,
                    position="after",
                    meta={"litlib_frame": fid, "litlib_role": "body"},
                )
                inserted.extend([body_mid, ret_mid, footer_msgid])
                focus_msgid = body_mid

        frame = ActiveFrame(
            frame_id=fid,
            call_name=call_name,
            nb_path=nb_path,
            caller_msgid=caller_msgid,
            header_msgid=header_msgid,
            footer_msgid=footer_msgid,
            assign_target=eff_assign,
            inserted_msgids=inserted,
            saved_ns=saved_ns,
            inputs_bound=inputs_bound,
            inputs_spec=inputs_spec,
            replay_caller=replay_caller,
            direct_parent_return=direct_parent_return,
            explicit_edit=explicit_edit,
            raw_call_name=raw_call_name or call_name,
            had_inputs_cell=had_inputs_cell,
            return_type=call_return_type,
        )
        self._frame_stack.append(frame)
        self._save_checkpoint()
        if focus_msgid:
            last_inserted = inserted[-1] if inserted else focus_msgid
            top_anchor = caller_msgid or header_msgid

            async def _focus_body() -> None:
                if self._frame_stack and self._frame_stack[-1] is frame:
                    await self.dh.focus_cell(
                        focus_msgid,
                        edit=(focus_msgid != header_msgid),
                        wait_for_mid=last_inserted,
                        scroll_top_mid=top_anchor,
                        frame_id=frame.frame_id,
                        record_frame_key=True,
                    )
            await self._aschedule_post_run(_focus_body)

        tone = "rose" if error_summary else "indigo"
        title = (
            f"↳ Unfolded ${call_name} on error ({error_summary})"
            if error_summary
            else (f"↳ Editing ${call_name} inline" if is_edit else f"↳ Building ${call_name} inline")
        )
        detail = f"Isolated scope bound: {', '.join(inputs_bound.keys()) or '(no args)'}. Run %return <expr> when ready."
        return _LitlibCard(title, detail, tone=tone)

    # ------------------------------------------------------------------
    # `%return` & `%revert`
    # ------------------------------------------------------------------

    async def _aclear_caller_banner(self, caller_msgid: str | None, frame_id: str) -> None:
        """Remove our transient `_LitlibCard` + `_LitlibPause` outputs from `caller_msgid`."""
        if not (self.dh.available and caller_msgid and hasattr(self.dh._dh, "read_msgid")):
            return
        try:
            msg = await self.dh._acall("read_msgid", caller_msgid, raw_outputs=True)
            outputs = (msg or {}).get("output") or []
            if isinstance(outputs, list):
                for i, out in enumerate(outputs):
                    if isinstance(out, dict) and out.get("metadata", {}).get("litlib_frame") == frame_id:
                        end = i + 1
                        if end < len(outputs) and isinstance(outputs[end], dict) and outputs[end].get("ename") == "_LitlibPause":
                            end += 1
                        await self.dh.update_msg(caller_msgid, output=json.dumps(outputs[:i] + outputs[end:]))
                        break
        except Exception:
            pass

    async def _acollect_frame_slice(
        self,
        frame: ActiveFrame,
        *,
        return_msgid: str | None = None,
        include_all_inserted: bool = False,
    ) -> tuple[list[dict[str, Any]], list[str]]:
        """Return `(content_messages_to_save, all_frame_msgids_including_header)`."""
        if not self.dh.available or not frame.header_msgid:
            return [], []
        all_msgs = await self.dh.find_msgs()
        start_idx: int | None = None
        for i, m in enumerate(all_msgs):
            if str(m.get("id") or "") == frame.header_msgid:
                start_idx = i
                break
        if start_idx is None:
            return [], list(frame.inserted_msgids)

        curr_mid = return_msgid or await self.dh.current_msgid()
        end_idx = start_idx
        for i in range(start_idx + 1, len(all_msgs)):
            mid = all_msgs[i].get("id")
            if mid == frame.caller_msgid:
                break
            if mid in frame.inserted_msgids:
                end_idx = i
            if mid == curr_mid:
                if include_all_inserted:
                    end_idx = max(end_idx, i)
                elif all_msgs[i].get("content", "").lstrip().startswith("%return"):
                    end_idx = i
                    break

        frame_msgs = all_msgs[start_idx : end_idx + 1]
        all_ids = [str(m.get("id") or "") for m in frame_msgs if m.get("id")]
        # Always include the closing bookend footer in `all_ids` (for delete/collapse cleanup),
        # while excluding both header and footer bookends from `to_save`!
        if frame.footer_msgid and frame.footer_msgid not in all_ids:
            all_ids.append(frame.footer_msgid)
        bookend_ids = {frame.header_msgid, frame.footer_msgid}
        to_save = [
            m
            for m in frame_msgs
            if str(m.get("id") or "") not in bookend_ids
            and (m.get("meta") or {}).get("litlib_role") not in ("header", "footer")
        ]
        return to_save, all_ids

    async def _aschedule_post_run(self, fn: Any) -> None:
        if self._post_run_registered:
            self._pending_post_run.append(fn)
        else:
            await fn()

    @staticmethod
    def _extract_top_level_bound_names(source: str) -> set[str]:
        """Return top-level variable/function/class/import names bound by a promoted code cell."""
        if not source.strip():
            return set()
        cleaned_lines = [ln for ln in source.splitlines() if not ln.lstrip().startswith(("%", "!"))]
        try:
            py_src = transform_source("\n".join(cleaned_lines))
            tree = ast.parse(py_src)
        except SyntaxError:
            return set()

        names: set[str] = set()

        def _collect_target(t: ast.AST) -> None:
            if isinstance(t, ast.Name):
                names.add(t.id)
            elif isinstance(t, (ast.Tuple, ast.List)):
                for elt in t.elts:
                    _collect_target(elt)
            elif isinstance(t, ast.Starred):
                _collect_target(t.value)

        def _walk_stmts(stmts: list[ast.stmt]) -> None:
            for stmt in stmts:
                if isinstance(stmt, ast.Assign):
                    for t in stmt.targets:
                        _collect_target(t)
                elif isinstance(stmt, (ast.AnnAssign, ast.AugAssign)):
                    _collect_target(stmt.target)
                elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    names.add(stmt.name)
                elif isinstance(stmt, ast.Import):
                    for alias in stmt.names:
                        names.add(alias.asname or alias.name.split(".")[0])
                elif isinstance(stmt, ast.ImportFrom):
                    for alias in stmt.names:
                        if alias.name != "*":
                            names.add(alias.asname or alias.name)
                elif isinstance(stmt, (ast.For, ast.AsyncFor)):
                    _collect_target(stmt.target)
                    _walk_stmts(stmt.body)
                    _walk_stmts(stmt.orelse)
                elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                    for item in stmt.items:
                        if item.optional_vars is not None:
                            _collect_target(item.optional_vars)
                    _walk_stmts(stmt.body)
                elif isinstance(stmt, (ast.If, ast.While)):
                    _walk_stmts(stmt.body)
                    _walk_stmts(stmt.orelse)
                elif isinstance(stmt, (ast.Try, ast.TryStar)):
                    _walk_stmts(stmt.body)
                    for h in stmt.handlers:
                        if h.name:
                            names.add(h.name)
                        _walk_stmts(h.body)
                    _walk_stmts(stmt.orelse)
                    _walk_stmts(stmt.finalbody)

        _walk_stmts(tree.body)
        return names

    async def aemit(
        self,
        value: Any,
        *,
        on_return: str | None = None,
        return_type: str | None = None,
        _return_msgid: str | None = None,
        _implicit_none: bool = False,
    ) -> Any:
        """Finish the active inline frame: validate `-> T`, save `.ipynb`, compile, index, restore parent RAM, fold/delete."""
        if not self._frame_stack:
            return value

        frame = self._frame_stack[-1]
        eff_action = on_return or self.config.on_return
        to_save, all_frame_ids = await self._acollect_frame_slice(frame, return_msgid=_return_msgid)

        # Ephemeral `$?` AI scratchpad approval path: cache by `(context_hash, prompt)` without compiling/indexing.
        # Any non-return cell inside the scratchpad marked Export (`exported=1` or `#| export`) is promoted into the main dialog!
        if frame.is_ai_scratch:
            from litlib.resolver import _EXPORT_DIRECTIVE

            eff_value = value
            if _implicit_none:
                ai_reply = ""
                for m in reversed(to_save):
                    if m.get("msg_type") == "prompt" and str(m.get("output") or "").strip():
                        ai_reply = str(m["output"]).strip()
                        break
                eff_value = _LitlibAnswer(ai_reply, cached=False, cache_key=frame.ai_cache_key)

            promoted_ids: set[str] = set()
            promoted_names: set[str] = set()
            for m in to_save:
                mid = str(m.get("id") or "")
                if not mid:
                    continue
                mtype = m.get("msg_type", "code")
                src = str(m.get("content") or "")
                if mtype == "code" and any(parse_return_line(ln) is not None for ln in src.splitlines()):
                    continue
                is_marked = bool(m.get("exported"))
                if not is_marked and mtype == "code":
                    for ln in src.splitlines():
                        if ln.strip():
                            is_marked = bool(_EXPORT_DIRECTIVE.match(ln))
                            break
                if is_marked:
                    promoted_ids.add(mid)
                    if mtype == "code":
                        promoted_names.update(self._extract_top_level_bound_names(src))

            if to_save:
                nb = messages_to_notebook(to_save)
                res_kind = "markdown"
                res_val: Any = str(eff_value)
                if not isinstance(eff_value, _LitlibAnswer) and isinstance(
                    eff_value, (bool, int, float, str, list, dict, type(None))
                ):
                    try:
                        json.dumps(eff_value)
                        res_kind = "json"
                        res_val = eff_value
                    except (TypeError, ValueError):
                        res_kind = "markdown"
                        res_val = str(eff_value)
                nb.metadata["litlib"] = {
                    "version": 1,
                    "kind": "ai_scratch",
                    "prompt": frame.ai_prompt,
                    "context_hash": frame.ai_context_hash,
                    "cache_key": frame.ai_cache_key,
                    "saved_at": round(time.time(), 3),
                    "result_kind": res_kind,
                    "result_value": res_val,
                    "promoted_count": len(promoted_ids),
                }
                write_notebook(nb, frame.nb_path)
                self._prune_ai_scratch_cache()

            promoted_bindings: dict[str, Any] = {}
            if self.ip is not None and promoted_names:
                for k in promoted_names:
                    if k in self.ip.user_ns and k not in self._baseline_keys and not _is_ipython_internal_key(k):
                        promoted_bindings[k] = self.ip.user_ns[k]

            self._frame_stack.pop()
            self._pop_strict_ns(frame, return_value=eff_value, bind_return=True)
            if self.ip is not None and promoted_bindings:
                self.ip.user_ns.update(promoted_bindings)
                if frame.assign_target:
                    self.ip.user_ns[frame.assign_target] = eff_value
            self._save_checkpoint()

            async def _cleanup_ai_ui() -> None:
                await self._aclear_caller_banner(frame.caller_msgid, frame.frame_id)
                if not self.dh.available or not all_frame_ids:
                    return
                if eff_action == "delete":
                    to_del = [mid for mid in all_frame_ids if mid not in promoted_ids]
                    if to_del:
                        await self.dh.del_msgs(to_del)
                else:
                    header_id = all_frame_ids[0]
                    boundary_id = frame.footer_msgid or all_frame_ids[-1]
                    for mid in all_frame_ids[1:]:
                        if mid == boundary_id or mid in promoted_ids:
                            continue
                        await self.dh.update_msg(mid, skipped=1, i_collapsed=1, o_collapsed=1)
                    await self.dh.update_msg(
                        header_id,
                        content=f'#### ✓ `$?` approved (`{frame.ai_cache_key[:6]}`)',
                        skipped=1,
                        heading_collapsed=1,
                    )
                if frame.caller_msgid:
                    if isinstance(eff_value, _LitlibAnswer):
                        out_payload = json.dumps(
                            [
                                {
                                    "output_type": "display_data",
                                    "data": {
                                        "text/markdown": str(eff_value),
                                        "text/plain": str(eff_value),
                                    },
                                    "metadata": {},
                                }
                            ]
                        )
                    else:
                        out_payload = json.dumps(
                            [
                                {
                                    "output_type": "execute_result",
                                    "data": {"text/plain": repr(eff_value)},
                                    "metadata": {},
                                    "execution_count": None,
                                }
                            ]
                        )
                    await self.dh.update_msg(frame.caller_msgid, output=out_payload)
                    await self.dh.focus_cell(
                        frame.caller_msgid, edit=False, stay_mid=frame.caller_msgid, frame_id=frame.frame_id
                    )

            await self._aschedule_post_run(_cleanup_ai_ui)
            return eff_value

        # Validate `# inputs:` and `%return expr -> T` BEFORE saving or closing the frame so mismatches keep it open!
        live_ns = self.ip.user_ns if self.ip is not None else None
        explicit_pi: ParsedInputs | None = None
        for m in to_save:
            if m.get("msg_type", "code") == "code":
                pi = parse_inputs_cell(str(m.get("content") or ""))
                if pi is not None:
                    explicit_pi = pi
                    break
        if explicit_pi is not None:
            eff_inputs = explicit_pi
            eff_inputs_spec = explicit_pi.raw_spec
        elif frame.had_inputs_cell:
            # User deleted the `# inputs:` cell during `$!` edit -> drop old type annotations while keeping names/defaults
            old_pi = parse_inputs_spec(frame.inputs_spec, style="meta")
            eff_inputs_spec = self._format_valid_signature(
                [(p.name, None, p.default_expr) for p in old_pi.params]
            )
            eff_inputs = parse_inputs_spec(eff_inputs_spec, style="meta")
        else:
            eff_inputs_spec = frame.inputs_spec
            eff_inputs = parse_inputs_spec(eff_inputs_spec, style="meta")
        self._validate_input_annotations(frame.call_name, eff_inputs, frame.inputs_bound, live_ns)

        eff_return_type = return_type
        if eff_return_type is None and to_save:
            for ln in reversed(str(to_save[-1].get("content") or "").splitlines()):
                pr = parse_return_line(ln)
                if pr is not None:
                    eff_return_type = pr.return_type
                    break
        if eff_return_type is None and frame.return_type:
            eff_return_type = frame.return_type
            if to_save:
                to_save = [dict(m) for m in to_save]
                for idx in range(len(to_save) - 1, -1, -1):
                    if to_save[idx].get("msg_type", "code") == "code":
                        updated_ret = self._rewrite_return_cell_type(str(to_save[idx].get("content") or ""), eff_return_type)
                        if updated_ret != to_save[idx].get("content"):
                            to_save[idx]["content"] = updated_ret
                            break
        if eff_return_type:
            self._validate_return_type(frame.call_name, value, eff_return_type, live_ns, strict=True)

        # If any input parameter carries a type annotation, always persist `# inputs: ...` on first save
        # (matching how `-> ReturnType` is always persisted on `%return`) so saved notebooks are self-describing!
        if (
            to_save
            and explicit_pi is None
            and not frame.had_inputs_cell
            and eff_inputs_spec
            and any(bool(p.annotation) for p in eff_inputs.params)
        ):
            to_save = [dict(m) for m in to_save]
            insert_at = 0
            while insert_at < len(to_save) and to_save[insert_at].get("msg_type") == "note":
                insert_at += 1
            to_save.insert(insert_at, {"msg_type": "code", "content": f"# inputs: {eff_inputs_spec}".rstrip()})

        # 1. Save full literate dialog to `notebooks/<call_name>.ipynb` (with inputs signature in metadata) & compile
        if to_save:
            nb = messages_to_notebook(to_save, inputs_spec=eff_inputs_spec)
            write_notebook(nb, frame.nb_path)
            compile_notebook(frame.nb_path, self.root_dir, notebooks_dir=self.config.notebooks_dir, force=True)
            self.index.index_notebook(frame.nb_path, force=True)

        # 2. Restore parent Python RAM namespace & bind `res = value`
        self._frame_stack.pop()
        self._pop_strict_ns(frame, return_value=value, bind_return=True)
        self._save_checkpoint()

        # 3. Fold (`collapse`) or remove (`delete`) builder cells cleanly AFTER `%return` finishes,
        #    then auto-resume multi-`$` / `%return $!child()` caller cells (or keep focus anchored cleanly on caller).
        async def _cleanup_ui() -> None:
            await self._aclear_caller_banner(frame.caller_msgid, frame.frame_id)
            if not self.dh.available or not all_frame_ids:
                return
            boundary_id: str | None = None
            if eff_action == "delete":
                await self.dh.del_msgs(all_frame_ids)
            else:
                header_id = all_frame_ids[0]
                boundary_id = frame.footer_msgid or all_frame_ids[-1]
                # Collapse child cells FIRST so updating them cannot re-expand the collapsed heading!
                for mid in all_frame_ids[1:]:
                    if mid == boundary_id:
                        continue
                    await self.dh.update_msg(mid, skipped=1, i_collapsed=1, o_collapsed=1)
                await self.dh.update_msg(
                    header_id,
                    content=f"#### ✓ `${frame.call_name}` (saved → `{frame.nb_path.name}`)",
                    skipped=1,
                    heading_collapsed=1,
                )

            async def _focus_after_caller() -> None:
                if not frame.caller_msgid:
                    return
                anchor_id = frame.caller_msgid if eff_action == "delete" else (boundary_id or frame.caller_msgid)
                target_mid = frame.caller_msgid
                try:
                    msgs = await self.dh.find_msgs()
                    for i, m in enumerate(msgs):
                        if str(m.get("id") or "") == anchor_id:
                            if i + 1 < len(msgs) and msgs[i + 1].get("id"):
                                target_mid = str(msgs[i + 1]["id"])
                            break
                except Exception:
                    pass
                await self.dh.focus_cell(target_mid, edit=False, stay_mid=frame.caller_msgid, frame_id=frame.frame_id)

            if (frame.direct_parent_return or frame.replay_caller) and frame.caller_msgid:
                # Preserve `$!child` verbatim in literate notebooks (compiled `$parent()` ignores `!`,
                # while `$!parent()` keeps `$!child` so edit mode propagates cleanly!).
                if frame.direct_parent_return and self._frame_stack:
                    # Directly complete the parent frame's `%return $child()` right inside this post-run loop
                    # (zero `run_cells` round-trip, works to arbitrary nesting depth!).
                    await self.aemit(value, _return_msgid=frame.caller_msgid)
                else:
                    self._replay_return_values[(frame.caller_msgid, frame.call_name)] = value
                    caller_src = ""
                    cmsg = await self.dh.read_msg_by_id(frame.caller_msgid)
                    if isinstance(cmsg, dict):
                        caller_src = str(cmsg.get("content") or "")
                    if self.ip is not None and caller_src.strip():
                        # Replay directly in `self.ip.user_ns` through our own `ipython_input_transformer`
                        # (works identically in SolveIt's `kernmini`, ipykernel, and tests; never hits
                        # `dialoghelper.core.run_cells` bypassing `input_transformers_cleanup`!).
                        stack_before = len(self._frame_stack)
                        prev_override = self.dh._msgid_override
                        self.dh._msgid_override = frame.caller_msgid
                        out_buf = io.StringIO()
                        try:
                            rewritten = "".join(ipython_input_transformer(caller_src.splitlines(keepends=True)))
                            code_obj = compile(
                                rewritten,
                                "<litlib replay>",
                                "exec",
                                flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT,
                            )
                            with contextlib.redirect_stdout(out_buf):
                                res = eval(code_obj, self.ip.user_ns, self.ip.user_ns)
                                if inspect.iscoroutine(res):
                                    await res
                        except _LitlibPause:
                            pass
                        finally:
                            self.dh._msgid_override = prev_override
                        if len(self._frame_stack) == stack_before:
                            # Whole multi-`$` cell completed cleanly: clear all memos for this caller cell!
                            for k in [k for k in self._replay_return_values if k[0] == frame.caller_msgid]:
                                self._replay_return_values.pop(k, None)
                            replayed_out = out_buf.getvalue()
                            if replayed_out and frame.caller_msgid:
                                out_payload = json.dumps(
                                    [{"output_type": "stream", "name": "stdout", "text": replayed_out}]
                                )
                                await self.dh.update_msg(frame.caller_msgid, output=out_payload)
                            await _focus_after_caller()
                        return
                    await self.dh.run_cells(frame.caller_msgid)
            elif frame.caller_msgid:
                # For bare `$fn(...)` expressions (no assignment), display `repr(value)` in the caller's output.
                if frame.assign_target is None and value is not None:
                    out_payload = json.dumps(
                        [
                            {
                                "output_type": "execute_result",
                                "data": {"text/plain": repr(value)},
                                "metadata": {},
                                "execution_count": None,
                            }
                        ]
                    )
                    await self.dh.update_msg(frame.caller_msgid, output=out_payload)
                # Advance focus to the cell right after the completed `$` call (Shift+Enter flow),
                # falling back to `caller_msgid` only if it is the last cell in the dialog.
                await _focus_after_caller()

        await self._aschedule_post_run(_cleanup_ui)
        return value

    def emit(
        self,
        value: Any,
        *,
        on_return: str | None = None,
        return_type: str | None = None,
        _implicit_none: bool = False,
    ) -> Any:
        """Sync `%return` for non-top-level code; top-level cells await `aemit()`."""
        if not self._frame_stack:
            return value
        return _run_now(
            self.aemit(value, on_return=on_return, return_type=return_type, _implicit_none=_implicit_none)
        )

    async def arevert(self) -> _LitlibCard:
        """Undo an active inline frame back to its exact previous state (works in-memory AND after a kernel restart)."""
        if self._frame_stack:
            frame = self._frame_stack.pop()
            if frame.caller_msgid:
                for k in [k for k in self._replay_return_values if k[0] == frame.caller_msgid]:
                    self._replay_return_values.pop(k, None)
            _, all_ids = await self._acollect_frame_slice(frame, include_all_inserted=True)
            ids_to_del = all_ids or list(frame.inserted_msgids)
            self._pop_strict_ns(frame, bind_return=False)
            self._save_checkpoint()

            async def _cleanup_revert() -> None:
                await self._aclear_caller_banner(frame.caller_msgid, frame.frame_id)
                if ids_to_del:
                    await self.dh.del_msgs(ids_to_del)
                if frame.caller_msgid:
                    await self.dh.focus_cell(frame.caller_msgid, edit=False, frame_id=frame.frame_id)

            await self._aschedule_post_run(_cleanup_revert)
            return _LitlibCard(f"↩ Reverted ${frame.call_name}", "Parent scope and dialog state restored.", tone="amber")

        # Crash-recovery path: restore from disk checkpoint after a kernel restart
        cp = self._checkpoint_file()
        if cp.is_file():
            try:
                frames_data = json.loads(cp.read_text(encoding="utf-8"))
                for rec in reversed(frames_data):
                    await self._aclear_caller_banner(rec.get("caller_msgid"), str(rec.get("frame_id") or ""))
                    mids = list(rec.get("inserted_msgids") or [])
                    if mids:
                        await self.dh.del_msgs(mids)
                cp.unlink(missing_ok=True)
                return _LitlibCard("↩ Reverted from checkpoint", "Cleared frame cells.", tone="amber")
            except Exception as exc:
                return _LitlibCard("Checkpoint revert failed", str(exc), tone="rose")

        return _LitlibCard("No active litlib frame", tone="amber")

    def revert(self) -> _LitlibCard:
        """Sync `%revert` for non-top-level code; top-level cells await `arevert()`."""
        return _run_now(self.arevert())

    # ------------------------------------------------------------------
    # Atomic AI / user refactoring: extract dialog cells -> `$name(...)`
    # ------------------------------------------------------------------

    async def aextract(
        self,
        name: str,
        msg_ids: list[str] | str,
        *,
        inputs: str = "",
        return_expr: str = "",
        return_type: str = "",
        assign: str = "",
        call_args: str = "",
        note: str = "",
        replace: bool = True,
        overwrite: bool = False,
    ) -> str:
        """Extract existing dialog messages into a git-clean compiled sub-notebook and replace them with `$name(...)`.

        Validates syntax and compiles BEFORE touching the current dialog, so errors never delete user cells.
        """
        if not self.dh.available:
            raise RuntimeError("litlib_extract requires SolveIt's dialoghelper to read/update dialog messages.")

        raw_ids = [s.strip() for s in (msg_ids.split(",") if isinstance(msg_ids, str) else msg_ids) if str(s).strip()]
        if not raw_ids:
            raise ValueError("litlib_extract: `msg_ids` must contain at least one message id.")

        nb_path, call_name = resolve_notebook_path(
            name,
            self.root_dir,
            notebooks_dir=self.config.notebooks_dir,
            current_dialog=self._active_dialog_path(),
        )
        if nb_path.is_file() and not overwrite:
            raise FileExistsError(
                f"Sub-notebook `${call_name}` already exists; pass `overwrite=True` or edit it with `$!{call_name}(...)`."
            )

        all_msgs = await self.dh.find_msgs()
        by_id = {str(m.get("id") or ""): m for m in all_msgs if m.get("id")}
        missing = [mid for mid in raw_ids if mid not in by_id]
        if missing:
            raise ValueError(f"litlib_extract: message id(s) not found in current dialog: {', '.join(missing)}")

        # Preserve natural dialog order for the selected messages
        wanted = set(raw_ids)
        ordered_msgs = [m for m in all_msgs if str(m.get("id") or "") in wanted]
        ordered_ids = [str(m["id"]) for m in ordered_msgs]

        # Build clean sub-notebook message list
        nb_msgs: list[dict[str, Any]] = []
        if note.strip():
            nb_msgs.append({"msg_type": "note", "content": note.strip()})
        has_return = False
        for m in ordered_msgs:
            content = str(m.get("content") or "")
            if m.get("msg_type", "code") == "code":
                for ln in content.splitlines():
                    if parse_return_line(ln) is not None:
                        has_return = True
                        break
            nb_msgs.append(dict(m))

        clean_ret_type = return_type.strip()
        if not has_return:
            ret_expr = return_expr.strip() or "None"
            ret_line = f"%return {ret_expr} -> {clean_ret_type}" if clean_ret_type else f"%return {ret_expr}"
            nb_msgs.append({"msg_type": "code", "content": ret_line})

        clean_inputs = inputs.strip()
        parsed_in = parse_inputs_spec(clean_inputs, style="meta")
        has_explicit_inputs = any(
            m.get("msg_type", "code") == "code" and parse_inputs_cell(str(m.get("content") or "")) is not None
            for m in nb_msgs
        )
        if not has_explicit_inputs and clean_inputs and any(bool(p.annotation) for p in parsed_in.params):
            insert_at = 0
            while insert_at < len(nb_msgs) and nb_msgs[insert_at].get("msg_type") == "note":
                insert_at += 1
            nb_msgs.insert(insert_at, {"msg_type": "code", "content": f"# inputs: {clean_inputs}".rstrip()})

        # Validate & compile BEFORE mutating the dialog (rolling back `nb_path` on any SyntaxError)
        prev_bytes = nb_path.read_bytes() if nb_path.is_file() else None
        nb = messages_to_notebook(nb_msgs, inputs_spec=clean_inputs)
        write_notebook(nb, nb_path)
        try:
            compile_notebook(nb_path, self.root_dir, notebooks_dir=self.config.notebooks_dir, force=True)
        except Exception:
            if prev_bytes is not None:
                nb_path.write_bytes(prev_bytes)
            else:
                nb_path.unlink(missing_ok=True)
            raise
        self.index.index_notebook(nb_path, force=True)

        args_part = call_args.strip() if call_args.strip() else ", ".join(p.name for p in parsed_in.params)
        call_expr = f"${call_name}({args_part})"
        call_line = f"{assign.strip()} = {call_expr}" if assign.strip() else call_expr
        sig_disp = parsed_in.signature_str() + (f" -> {clean_ret_type}" if clean_ret_type else "")

        if replace:
            await self.dh.add_msg(call_line, msg_type="code", msgid=ordered_ids[0], position="before")
            await self.dh.del_msgs(ordered_ids)
            return f"Extracted {len(ordered_ids)} cell(s) -> `${call_name}{sig_disp}` and replaced with `{call_line}`."
        return f"Extracted {len(ordered_ids)} cell(s) -> `${call_name}{sig_disp}` (call with `{call_line}`)."

    async def amove(
        self,
        src: str,
        dst: str,
        *,
        dry_run: bool = False,
        force: bool = False,
    ) -> str:
        """Move/rename a notebook or folder under `notebooks/`, updating the live dialog via dialoghelper."""
        from litlib.resolver import move_notebooks, rewrite_call_refs

        cur_dlg_str = self._current_dialog_path()
        cur_dlg_path = Path(cur_dlg_str).resolve() if cur_dlg_str else None
        skip_paths = {cur_dlg_path} if (cur_dlg_path and self.dh.available) else None

        res = move_notebooks(
            self.root_dir,
            src,
            dst,
            notebooks_dir=self.config.notebooks_dir,
            dry_run=dry_run,
            force=force,
            skip_paths=skip_paths,
        )

        rename_map: dict[str, str] = res.get("rename_map") or {}
        prefix_map: dict[str, str] = res.get("prefix_map") or {}
        live_updated: list[str] = []
        if (rename_map or prefix_map) and self.dh.available:
            msgs = await self.dh.find_msgs()
            for m in msgs:
                if m.get("msg_type") != "code" or m.get("skipped"):
                    continue
                mid = m.get("id")
                old_text = str(m.get("content") or "")
                if not mid or "$" not in old_text:
                    continue
                new_text = rewrite_call_refs(
                    old_text,
                    rename_map,
                    self.root_dir,
                    notebooks_dir=self.config.notebooks_dir,
                    current_dialog=cur_dlg_path,
                    prefix_map=prefix_map,
                )
                if new_text != old_text:
                    live_updated.append(mid)
                    if not dry_run:
                        await self.dh.update_msg(mid, content=new_text)

        if not dry_run and res["moved"]:
            self.index.refresh()

        lines: list[str] = []
        verb = "Would move" if dry_run else "Moved"
        for item in res["moved"]:
            lines.append(f"  {item['src']} -> {item['dst']} (${item['old_call_name']} -> ${item['new_call_name']})")
        for c in res["updated_callers"]:
            c_verb = "Would update" if dry_run else "Updated"
            lines.append(f"  {c_verb} caller: {c}")
        if live_updated:
            c_verb = "Would update" if dry_run else "Updated"
            lines.append(f"  {c_verb} {len(live_updated)} cell(s) in current dialog live via dialoghelper")
        for b in res["blocked"]:
            lines.append(f"  Skipped {b} (already exists; pass force=True to overwrite)")
        lines.append(f"{verb} {len(res['moved'])} notebook(s).")
        return "\n".join(lines)
