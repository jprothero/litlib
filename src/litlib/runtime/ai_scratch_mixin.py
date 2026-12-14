# Auto-exported by litlib from notebooks/litlib/runtime/ai_scratch_mixin.ipynb — do not edit by hand

"""Ephemeral `$?"..."` / `$?!"..."` AI scratchpad, promoted-cell binding extraction, and `(context_hash, prompt)` caching mixin."""

from __future__ import annotations

from ..resolver.codec import notebook_to_messages, read_notebook
from ..transform.parsers import parse_return_line
from ..transform.rewriter import transform_source
from .bridge import ActiveFrame, _LitlibAnswer, _LitlibCard, _LitlibPause, _is_ipython_internal_key

import ast
import hashlib
import json
import re
import uuid
from pathlib import Path
from typing import Any

class _AIScratchMixin:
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
                        "# Bare %return approves & returns the AI reply above (or use `%return <expr>` / `%revert`)\n%return",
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
                    "# Bare %return approves & returns the AI reply above (or use `%return <expr>` / `%revert`)\n%return",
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
                    await self.dh.run_prompt(p_mid)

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

    @staticmethod
    def _clean_solveit_ai_reply(raw: str) -> str:
        """Strip SolveIt tool-call / thinking / token-usage metadata blocks from a prompt cell's stored `output`."""
        txt = str(raw or "")
        if not txt.strip():
            return ""
        # 1. Strip known SolveIt HTML/XML tool-call, thinking, and usage wrapper blocks
        txt = re.sub(
            r"<(?:tool_call|tool_use|tool_result|tool|usage|thinking|thought|reasoning|meta)\b[^>]*>[\s\S]*?</(?:tool_call|tool_use|tool_result|tool|usage|thinking|thought|reasoning|meta)>",
            "",
            txt,
            flags=re.IGNORECASE,
        )
        txt = re.sub(
            r"<details\b[^>]*>[\s\S]*?</details>",
            lambda m: "" if re.search(r"\"(?:toolu_|prompt_tokens|completion_tokens|result|args)\"|tool-usage", m.group(0)) else m.group(0),
            txt,
            flags=re.IGNORECASE,
        )
        txt = re.sub(r"<!--\s*[\s\S]*?-->", "", txt)
        # 2. Strip bare top-level SolveIt tool-call / usage JSON objects (skipping fenced code blocks)
        dec = json.JSONDecoder()
        out: list[str] = []
        i = 0
        n = len(txt)
        in_fence = False
        while i < n:
            at_bol = i == 0 or txt[i - 1] == "\n"
            if at_bol:
                ls = txt[i : txt.find("\n", i) if txt.find("\n", i) != -1 else n].lstrip()
                if ls.startswith(("```", "~~~")):
                    in_fence = not in_fence
                if not in_fence and ls.startswith("{"):
                    brace_pos = txt.find("{", i)
                    if brace_pos != -1 and txt[i:brace_pos].strip() == "":
                        try:
                            obj, end_idx = dec.raw_decode(txt, brace_pos)
                        except ValueError:
                            obj = None
                        if isinstance(obj, dict):
                            keys = set(obj.keys())
                            is_tool = ({"id", "name", "args"} <= keys) or ({"name", "result"} <= keys) or ({"id", "name", "result"} <= keys)
                            is_usage = ("prompt_tokens" in keys) or ({"model", "cost"} <= keys) or ({"total_tokens", "cost"} <= keys)
                            if is_tool or is_usage:
                                i = end_idx
                                if i < n and txt[i] == "\r":
                                    i += 1
                                if i < n and txt[i] == "\n":
                                    i += 1
                                continue
            nl = txt.find("\n", i)
            if nl == -1:
                out.append(txt[i:])
                break
            out.append(txt[i : nl + 1])
            i = nl + 1
        cleaned = re.sub(r"\n{3,}", "\n\n", "".join(out)).strip()
        return cleaned or txt.strip()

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

__all__ = ['_AIScratchMixin']
