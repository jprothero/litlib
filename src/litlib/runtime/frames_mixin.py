# Auto-exported by litlib from notebooks/litlib/runtime/frames_mixin.ipynb — do not edit by hand

"""Inline frame lifecycle mixin (`_FramesMixin`): strict namespace push/pop, inline unfold, `%return` (`aemit`), and `%revert` (`arevert`)."""

from __future__ import annotations

from ..resolver.codec import extract_notebook_signature, messages_to_notebook, notebook_to_messages, read_notebook, write_notebook
from ..resolver.compiler import compile_notebook
from ..resolver.paths import _EXPORT_DIRECTIVE
from ..transform.parsers import parse_inputs_cell, parse_inputs_spec, parse_return_line
from ..transform.rewriter import append_args_to_dollar_call, ipython_input_transformer, is_arg_line
from ..transform.types import ParsedInputs
from .bridge import ActiveFrame, _LitlibAnswer, _LitlibCard, _LitlibPause, _is_direct_return_call, _is_ipython_internal_key, _needs_caller_replay, _run_now

import ast
import contextlib
import inspect
import io
import json
import re
import time
import uuid
from pathlib import Path
from typing import Any

class _FramesMixin:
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
        error_tb: str = "",
        error_cell_idx: int | None = None,
        crash_locals: dict[str, Any] | None = None,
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
        frame_ns = dict(inputs_bound)
        if crash_locals:
            frame_ns.update(crash_locals)
        saved_ns = self._push_strict_ns(frame_ns)

        inserted: list[str] = []
        header_msgid: str | None = None
        footer_msgid: str | None = None
        focus_msgid: str | None = None
        had_inputs_cell = False
        attached_error = False
        footer_text = f"#### ↰ `${call_name}`"
        if self.dh.available:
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
            header_text = f"#### ↳ `${call_name}{sig_disp}`{mismatch_line}"
            footer_text = f"#### ↰ `${call_name}{sig_disp}`"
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
                failing_mid: str | None = None
                updated_inputs = False
                # Find the last code cell containing `%return` so `$!fn(...) -> NewType` updates its `-> T` cleanly
                last_ret_idx = -1
                code_msg_indices: list[int] = []
                for i_m, m_item in enumerate(existing_msgs):
                    if m_item["msg_type"] == "code":
                        code_msg_indices.append(i_m)
                        if any(
                            parse_return_line(ln) is not None
                            for ln in str(m_item["content"]).splitlines()
                        ):
                            last_ret_idx = i_m
                err_target_msg_idx: int | None = None
                err_output_json: str = ""
                if error_summary and code_msg_indices:
                    if error_cell_idx is not None and 1 <= error_cell_idx <= len(code_msg_indices):
                        err_target_msg_idx = code_msg_indices[error_cell_idx - 1]
                    elif last_ret_idx != -1:
                        err_target_msg_idx = last_ret_idx
                    else:
                        err_target_msg_idx = code_msg_indices[-1]
                    ename, _, evalue = error_summary.partition(": ")
                    ename = ename.strip() or "Exception"
                    evalue = evalue.strip()
                    _R, _C, _G, _BG, _Z = "\x1b[0;31m", "\x1b[0;36m", "\x1b[0;32m", "\x1b[1;32m", "\x1b[0m"
                    pad = " " * max(2, 42 - len(ename))
                    tb_lines = [
                        f"{_R}{'-' * 75}{_Z}",
                        f"{_R}{ename}{_Z}{pad}Traceback (most recent call last)",
                    ]
                    last_lineno = ""
                    for raw_ln in error_tb.rstrip().splitlines():
                        if raw_ln.startswith("in $"):
                            hdr = raw_ln.rstrip(":")
                            m_lno = re.search(r"line (\d+)", hdr)
                            last_lineno = m_lno.group(1) if m_lno else ""
                            tb_lines.append(f"{_C}in {_G}{hdr[3:]}{_Z}")
                        elif raw_ln.startswith("File "):
                            hdr = raw_ln.rstrip(":")
                            m_lno = re.search(r"line (\d+)", hdr)
                            last_lineno = m_lno.group(1) if m_lno else ""
                            tb_lines.append(f"{_C}{hdr}{_Z}")
                        elif raw_ln.startswith("  ") and last_lineno:
                            tb_lines.append(f"{_BG}----> {last_lineno}{_Z} {raw_ln[2:]}")
                            last_lineno = ""
                        else:
                            tb_lines.append(raw_ln)
                    tb_lines.append("")
                    tb_lines.append(f"{_R}{ename}{_Z}: {evalue}" if evalue else f"{_R}{ename}{_Z}")
                    err_output_json = json.dumps(
                        [
                            {
                                "output_type": "error",
                                "ename": ename,
                                "evalue": evalue,
                                "traceback": tb_lines,
                            }
                        ]
                    )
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
                    if explicit_edit and m_idx == last_ret_idx and call_return_type:
                        cell_content = self._rewrite_return_cell_type(cell_content, call_return_type)
                    cell_output = err_output_json if (err_target_msg_idx == m_idx and err_output_json) else cell_msg["output"]
                    mid = await self.dh.add_msg(
                        cell_content,
                        msg_type=cell_msg["msg_type"],
                        msgid=anchor,
                        position="after",
                        output=cell_output,
                        exported=cell_msg["exported"],
                        skipped=cell_msg["skipped"],
                        i_collapsed=cell_msg["i_collapsed"],
                        o_collapsed=cell_msg["o_collapsed"],
                        heading_collapsed=cell_msg["heading_collapsed"],
                        pinned=cell_msg["pinned"],
                        meta={"litlib_frame": fid, "litlib_role": "inputs" if is_in_cell else "body"},
                    )
                    inserted.append(mid)
                    if err_target_msg_idx == m_idx and err_output_json:
                        failing_mid = mid
                        attached_error = True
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
                    meta={"litlib_frame": fid, "litlib_role": "footer", "litlib_call": call_name},
                )
                inserted.append(footer_msgid)
                focus_msgid = failing_mid or first_body_mid or first_code_mid or header_msgid
            else:
                # Fresh minimal scaffold:
                # - `inputs_style="meta"` (default): 3 cells [header, body, footer] (inputs stored in metadata)
                # - `inputs_style="comment"|"magic"`: 4 cells [header, inputs, body, footer]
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
                    meta={"litlib_frame": fid, "litlib_role": "footer", "litlib_call": call_name},
                )
                body_mid = await self.dh.add_msg(
                    "",
                    msg_type="code",
                    msgid=after_anchor,
                    position="after",
                    meta={"litlib_frame": fid, "litlib_role": "body"},
                )
                inserted.extend([body_mid, footer_msgid])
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
                    if (
                        self.ip is not None
                        and frame.assign_target
                        and frame.assign_target not in frame.inputs_bound
                    ):
                        self.ip.user_ns.pop(frame.assign_target, None)
                    if not error_summary:
                        await self._aclear_caller_banner(frame.caller_msgid, frame.frame_id)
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
            f"↳ ${call_name} — {error_summary}"
            if error_summary
            else (f"↳ Editing ${call_name} inline" if is_edit else f"↳ Building ${call_name} inline")
        )
        detail = "" if error_summary else f"Isolated scope bound: {', '.join(inputs_bound.keys()) or '(no args)'}. Run %return <expr> when ready."
        return _LitlibCard(title, detail, tone=tone, traceback_text=error_tb, attached_to_cell=attached_error)

    async def _aclear_caller_banner(self, caller_msgid: str | None, frame_id: str) -> None:
        """Remove our transient `_LitlibCard` + `_LitlibPause` outputs from `caller_msgid`."""
        if not (self.dh.available and caller_msgid and hasattr(self.dh._dh, "read_msgid")):
            return
        try:
            msg = await self.dh._acall("read_msgid", caller_msgid, raw_outputs=True)
            outputs = (msg or {}).get("output") or []
            if isinstance(outputs, list):
                kept = [
                    out
                    for out in outputs
                    if not (
                        isinstance(out, dict)
                        and (
                            out.get("metadata", {}).get("litlib_frame") == frame_id
                            or out.get("ename") == "_LitlibPause"
                        )
                    )
                ]
                if len(kept) != len(outputs):
                    await self.dh.update_msg(caller_msgid, output=json.dumps(kept) if kept else "")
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
        footer_idx: int | None = None
        if frame.footer_msgid:
            for i in range(start_idx + 1, len(all_msgs)):
                mid = str(all_msgs[i].get("id") or "")
                if mid == frame.caller_msgid:
                    break
                if mid == frame.footer_msgid:
                    footer_idx = i
                    break

        if footer_idx is not None:
            end_idx = footer_idx
            # If the user submitted `%return` (or `%revert`) via SolveIt's bottom composer (below `#### ↰`),
            # include everything up through `curr_mid` so those cells are both saved and cleaned up!
            if curr_mid:
                for i in range(footer_idx + 1, len(all_msgs)):
                    mid = str(all_msgs[i].get("id") or "")
                    if mid == frame.caller_msgid:
                        break
                    if mid == curr_mid:
                        if include_all_inserted or any(
                            parse_return_line(ln) is not None
                            for ln in str(all_msgs[i].get("content") or "").splitlines()
                        ):
                            end_idx = i
                        break
        else:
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
                    elif any(parse_return_line(ln) is not None for ln in str(all_msgs[i].get("content") or "").splitlines()):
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
        # If the user authored in another cell (e.g. SolveIt's bottom composer) and left the blank scaffold `body` cell empty, drop it
        if len(to_save) > 1:
            non_blank_body = [
                m
                for m in to_save
                if not (
                    (m.get("meta") or {}).get("litlib_role") == "body"
                    and not str(m.get("content") or "").strip()
                )
            ]
            if non_blank_body:
                to_save = non_blank_body
        return to_save, all_ids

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

            eff_value = value
            if _implicit_none:
                ai_reply = ""
                for m in reversed(to_save):
                    if m.get("msg_type") == "prompt" and str(m.get("output") or "").strip():
                        ai_reply = self._clean_solveit_ai_reply(str(m["output"]))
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

        # Strip ephemeral `%arg ...` lines from saved code cells (dropping cells that held only `%arg`)
        if to_save:
            cleaned_save: list[dict[str, Any]] = []
            for m in to_save:
                if m.get("msg_type", "code") == "code":
                    raw_lines = str(m.get("content") or "").splitlines()
                    if any(is_arg_line(ln) for ln in raw_lines):
                        kept = [ln for ln in raw_lines if not is_arg_line(ln)]
                        if not "\n".join(kept).strip():
                            continue
                        m = {**m, "content": "\n".join(kept)}
                cleaned_save.append(m)
            to_save = cleaned_save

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
                        await self.dh.update_msg(mid, skipped=1)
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

            if frame.added_args and frame.caller_msgid:
                cmsg_patch = await self.dh.read_msg_by_id(frame.caller_msgid)
                if isinstance(cmsg_patch, dict):
                    old_caller = str(cmsg_patch.get("content") or "")
                    new_caller = append_args_to_dollar_call(
                        old_caller, frame.raw_call_name or frame.call_name, frame.added_args
                    )
                    if new_caller == old_caller and frame.raw_call_name and frame.raw_call_name != frame.call_name:
                        new_caller = append_args_to_dollar_call(old_caller, frame.call_name, frame.added_args)
                    if new_caller != old_caller:
                        await self.dh.update_msg(frame.caller_msgid, content=new_caller)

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

    async def aarg(self, spec: str) -> _LitlibCard:
        """Pull parent-scope variable(s) into the active inline frame's isolated RAM and signature (`%arg name[: Type][= default]`)."""
        if not self._frame_stack:
            raise RuntimeError("litlib: `%arg` can only be used inside an active inline `$` frame.")
        spec_clean = (spec or "").strip()
        if not spec_clean:
            raise ValueError("litlib: usage `%arg name[: Type][= default]` (e.g. `%arg scale` or `%arg scale: float`).")
        parsed_new = parse_inputs_spec(spec_clean, style="meta")
        if not parsed_new.params:
            raise ValueError(f"litlib: could not parse `%arg {spec_clean}`.")

        frame = self._frame_stack[-1]
        live_ns = self.ip.user_ns if self.ip is not None else {}
        cur_parsed = parse_inputs_spec(frame.inputs_spec, style="meta") if frame.inputs_spec.strip() else ParsedInputs((), "", "meta")
        merged_tuples: list[tuple[str, str | None, str | None]] = [
            (p.name, p.annotation, p.default_expr) for p in cur_parsed.params
        ]
        bound_labels: list[str] = []
        to_bind: list[tuple[str, Any, bool, str | None]] = []

        for p in parsed_new.params:
            found_in_parent = False
            val: Any = None
            for outer in reversed(self._frame_stack):
                if p.name in outer.saved_ns:
                    val = outer.saved_ns[p.name]
                    found_in_parent = True
                    break
            if not found_in_parent:
                if p.default_expr is not None:
                    val = eval(p.default_expr, live_ns, live_ns)
                elif p.name in frame.inputs_bound:
                    val = frame.inputs_bound[p.name]
                else:
                    raise NameError(
                        f"litlib: `{p.name}` is not defined in the parent scope "
                        f"(provide a default like `%arg {p.name}=...` or define it first)."
                    )
            if p.annotation:
                self._validate_input_annotations(
                    frame.call_name,
                    parse_inputs_spec(p.format_param(), style="meta"),
                    {p.name: val},
                    live_ns,
                )
            to_bind.append((p.name, val, found_in_parent, p.default_expr))
            bound_labels.append(p.format_param())

            # Merge into signature (updating existing param in place, or keeping non-defaulted params before defaulted ones)
            existing_idx = next((idx for idx, item in enumerate(merged_tuples) if item[0] == p.name), None)
            if existing_idx is not None:
                old_nm, old_ann, old_def = merged_tuples[existing_idx]
                merged_tuples[existing_idx] = (
                    old_nm,
                    p.annotation if p.annotation is not None else old_ann,
                    p.default_expr if p.default_expr is not None else old_def,
                )
            elif p.default_expr is None:
                first_def = next((idx for idx, item in enumerate(merged_tuples) if item[2] is not None), len(merged_tuples))
                merged_tuples.insert(first_def, (p.name, p.annotation, p.default_expr))
            else:
                merged_tuples.append((p.name, p.annotation, p.default_expr))

        new_spec = self._format_valid_signature(merged_tuples)
        for name, val, from_parent, def_expr in to_bind:
            if self.ip is not None:
                self.ip.user_ns[name] = val
            frame.inputs_bound[name] = val
            if from_parent and def_expr is None and name not in frame.added_args:
                frame.added_args.append(name)
        frame.inputs_spec = new_spec
        self._save_checkpoint()

        # Refresh unfolded frame header & footer (and explicit `# inputs:` cell if present) live in SolveIt
        if self.dh.available:
            sig_disp = f"({new_spec})" if new_spec else "()"
            if frame.return_type:
                sig_disp = f"{sig_disp} -> {frame.return_type}"
            if frame.header_msgid:
                await self.dh.update_msg(frame.header_msgid, content=f"#### ↳ `${frame.call_name}{sig_disp}`")
            if frame.footer_msgid:
                await self.dh.update_msg(frame.footer_msgid, content=f"#### ↰ `${frame.call_name}{sig_disp}`")
            if frame.had_inputs_cell:
                msgs_in_frame, _ = await self._acollect_frame_slice(frame, include_all_inserted=True)
                for m in msgs_in_frame:
                    if m.get("msg_type", "code") == "code" and parse_inputs_cell(str(m.get("content") or "")) is not None:
                        lines = str(m.get("content") or "").splitlines()
                        first_ln = lines[0].strip() if lines else ""
                        if first_ln.startswith("%%inputs"):
                            updated_in = f"%%inputs\n{new_spec}".rstrip()
                        else:
                            head = f"%inputs {new_spec}".strip() if first_ln.startswith("%inputs") else f"# inputs: {new_spec}".rstrip()
                            updated_in = "\n".join([head, *lines[1:]]) if len(lines) > 1 else head
                        await self.dh.update_msg(str(m["id"]), content=updated_in)
                        break

        caller_note = (
            f" Caller cell will update with `{', '.join(frame.added_args)}` on `%return`."
            if frame.added_args
            else ""
        )
        return _LitlibCard(
            f"↳ Bound `{', '.join(bound_labels)}` into `${frame.call_name}`",
            f"Signature is now `{frame.call_name}({new_spec})`.{caller_note}",
            tone="indigo",
        )

    def arg(self, spec: str) -> _LitlibCard:
        """Sync `%arg` for non-top-level code; top-level cells await `aarg()`."""
        return _run_now(self.aarg(spec))

__all__ = ['_FramesMixin']
